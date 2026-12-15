#!/usr/bin/env python3
"""两仓台账（长线仓 + 短线仓）+ 短线预测台账。仅标准库。

用法（状态文件默认 ./portfolio.json，预测台账默认 ./predictions.csv）：
  init     初始化持仓
  plan     登记挂单（当天只登记，成交在次日 review 回填）
  review   回填一个交易日：按真实行情撮合挂单、更新净值、回填预测命中
  predict  登记当日短线预测（review 时自动判定方向/幅度命中）
  status   查看状态

  init:    ledger.py init --name X --code 000625 --secid 0.000625 --long-shares 10000 --short-shares 10000
                   --cost 10.18 --cash 21275 --long-cap 12000 --short-cap 10000
                   --long-ref 6.76 --short-ref 6.76 --base-date 2026-12-15 --base-close 6.53
  plan:    ledger.py plan --book long|short --side buy|sell --shares N [--price P] [--append]
  review:  ledger.py review --date 2026-12-16 --open O --high H --low L --close C
  predict: ledger.py predict --direction 上涨|震荡|下跌 --p-up 60 --p-flat 25 --p-down 15 --S 0.6
                   --lo 0.8 --hi 2.5 --s1 6.45 --s2 6.35 --r1 6.70 --r2 6.85 --A 2.5
                   --L 0.35 --target 10000 --long-advice 持有 --short-advice 卖出
           （predict 只算当日；同日重复 predict 覆盖该行）

成交规则：市价单按开盘价；限价买单 低≤价 成交、价=min(开盘,挂单价)；限价卖单 高≥价 成交、价=max(开盘,挂单价)。
费用计入成交价：长线 0.5%、短线 0.15%。卖出不得超过持仓，买入不得超过现金与上限，违规挂单标记 rejected、不成交。
同一日期 review 只生效一次。T+1 由流程保证：所有挂单都在登记后的下一个交易日开盘才撮合。
"""
import argparse
import csv
import json
import os
import sys

FEE = {"long": 0.005, "short": 0.0015}
PRED_HEADER = ["日期", "规则版本", "短线方向", "上涨概率%", "震荡概率%", "下跌概率%", "短线分S", "区间下限%", "区间上限%",
               "S1", "S2", "R1", "R2", "A", "长线分L", "长线目标股数", "长线建议", "短线建议",
               "实际开盘价", "实际收盘涨跌幅%", "方向命中", "幅度命中", "净值", "买入持有基准", "复盘备注"]


def load(path):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except FileNotFoundError:
        sys.exit(f"找不到状态文件 {path}，请先 init。")


def save(path, st):
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(st, fp, ensure_ascii=False, indent=2)


def update_nav(st, close):
    assets = st["cash"] + (st["long"]["shares"] + st["short"]["shares"]) * close
    nav = assets / st["base"]["assets"]
    nv = st["nav"]
    nv["value"] = round(nav, 6)
    nv["peak"] = max(nv["peak"], nav)
    nv["max_drawdown_pct"] = round((nv["peak"] / nav - 1) * 100, 4)
    nv["assets"] = round(assets, 2)
    nv["buy_hold_pct"] = round((close / st["base"]["close"] - 1) * 100, 4)


# ---------- predictions.csv ----------
def pred_read(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as fp:
        return list(csv.DictReader(fp))


def pred_write(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=PRED_HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in PRED_HEADER})


def cmd_init(a):
    for book, shares, ref in (("long", a.long_shares, a.long_ref), ("short", a.short_shares, a.short_ref)):
        if shares > 0 and not ref:
            sys.exit(f"init：{book} 仓持有 {shares} 股，必须给 --{book}-ref（规则成本起算价，通常取规则启用前一交易日收盘价）。")
    st = {
        "rule_version": a.rule_version,
        "stock": {"name": a.name, "code": a.code, "secid": a.secid},
        "fee": {"long": a.fee_long, "short": a.fee_short},
        "base": {"date": a.base_date, "close": a.base_close,
                 "assets": round(a.cash + (a.long_shares + a.short_shares) * a.base_close, 2)},
        "long": {"shares": a.long_shares, "cost": a.cost, "rule_cost": a.long_ref or None, "cap": a.long_cap,
                 "last_trade": None, "pending": []},
        "short": {"shares": a.short_shares, "cost": a.cost, "rule_cost": a.short_ref or None, "cap": a.short_cap,
                  "last_trade": None, "pending": [], "realized": 0.0, "trades": 0},
        "cash": round(a.cash, 2), "last_close": a.base_close,
        "nav": {"value": 1.0, "peak": 1.0, "max_drawdown_pct": 0.0},
        "last_run": a.base_date, "last_exec": None,
    }
    update_nav(st, a.base_close)
    save(a.state, st)
    return {"ok": True, "base": st["base"], "long": st["long"], "short": st["short"], "cash": st["cash"]}


def cmd_plan(a):
    st = load(a.state)
    b = st[a.book]
    order = {"side": a.side, "shares": a.shares, "type": "limit" if a.price else "open",
             "price": a.price, "created": a.date or st["last_run"]}
    if a.side == "sell" and a.shares > b["shares"]:
        sys.exit(f"plan：{a.book} 仓只持有 {b['shares']} 股，不能挂卖 {a.shares} 股。")
    if a.side == "buy" and b["shares"] + a.shares > b["cap"]:
        sys.exit(f"plan：买入 {a.shares} 股后将达 {b['shares'] + a.shares} 股，超过上限 {b['cap']}。")
    if not a.append:
        b["pending"] = []
    b["pending"].append(order)
    save(a.state, st)
    return {"ok": True, "book": a.book, "pending": b["pending"]}


def fill(st, book, order, rates):
    rate = st["fee"][book]
    op, hi, lo = rates["open"], rates["high"], rates["low"]
    b = st[book]
    if order["type"] == "open":
        price = op
    elif order["side"] == "buy":
        price = min(op, order["price"]) if lo <= order["price"] else None
    else:
        price = max(op, order["price"]) if hi >= order["price"] else None
    if price is None:
        return None
    n = order["shares"]
    if order["side"] == "buy":
        px = round(price * (1 + rate), 4)
        amount = round(px * n, 2)
        if amount > st["cash"] + 1e-6:
            return {"rejected": True, "book": book, "side": "buy", "shares": n, "reason": "现金不足"}
        if b["shares"] + n > b["cap"]:
            return {"rejected": True, "book": book, "side": "buy", "shares": n, "reason": "超出持仓上限"}
        st["cash"] = round(st["cash"] - amount, 2)
        rc = b["rule_cost"]
        b["rule_cost"] = px if not rc or not b["shares"] else round((rc * b["shares"] + px * n) / (b["shares"] + n), 4)
        b["shares"] += n
    else:
        if n > b["shares"]:
            return {"rejected": True, "book": book, "side": "sell", "shares": n, "reason": f"持仓只有 {b['shares']} 股"}
        px = round(price * (1 - rate), 4)
        amount = round(px * n, 2)
        st["cash"] = round(st["cash"] + amount, 2)
        if book == "short":
            b["realized"] = round(b["realized"] + (px - (b["rule_cost"] or px)) * n, 2)
            b["trades"] += 1
        b["shares"] -= n
        if b["shares"] == 0:
            b["rule_cost"] = None
    b["last_trade"] = rates["date"]
    return {"book": book, "side": order["side"], "shares": n, "raw_price": price, "price_with_fee": px, "amount": amount}


def cmd_predict(a):
    rows = [r for r in pred_read(a.pred) if r["日期"] != a.date]
    total = a.p_up + a.p_flat + a.p_down
    if total != 100:
        sys.exit(f"predict：三态概率之和应为 100，现在是 {total}。")
    rows.append({"日期": a.date, "规则版本": a.rule_version, "短线方向": a.direction,
                 "上涨概率%": a.p_up, "震荡概率%": a.p_flat, "下跌概率%": a.p_down, "短线分S": a.S,
                 "区间下限%": a.lo, "区间上限%": a.hi, "S1": a.s1, "S2": a.s2, "R1": a.r1, "R2": a.r2, "A": a.A,
                 "长线分L": a.L, "长线目标股数": a.target, "长线建议": a.long_advice, "短线建议": a.short_advice,
                 "复盘备注": a.note or ""})
    rows.sort(key=lambda r: r["日期"])
    pred_write(a.pred, rows)
    return {"ok": True, "date": a.date, "rows": len(rows)}


def cmd_review(a):
    st = load(a.state)
    if a.date <= st["last_run"]:
        sys.exit(f"{a.date} 不晚于已回填的 {st['last_run']}：同一天只能回填一次。")
    rates = {"date": a.date, "open": a.open, "high": a.high, "low": a.low}
    fills, kept = [], []
    for book in ("long", "short"):
        pend = st[book]["pending"]
        st[book]["pending"] = []
        for o in pend:
            r = fill(st, book, o, rates)
            if r is None:
                st[book]["pending"].append(o)
                kept.append({"book": book, **o})
            else:
                fills.append(r)
    if any(not f.get("rejected") for f in fills):
        st["last_exec"] = a.date
    st["last_run"] = a.date
    prev_close = st["last_close"]
    st["last_close"] = a.close
    update_nav(st, a.close)

    pct = round((a.close / prev_close - 1) * 100, 4)
    pred_note = "当日无预测记录"
    rows = pred_read(a.pred)
    for r in rows:
        if r["日期"] == a.date:
            band = 0.6 * float(r["A"]) if r.get("A") not in ("", None) else 1.0
            actual = "震荡" if abs(pct) < band else ("上涨" if pct > 0 else "下跌")
            r["实际开盘价"], r["实际收盘涨跌幅%"] = a.open, pct
            r["方向命中"] = "是" if actual == r["短线方向"] else "否"
            r["幅度命中"] = "是" if float(r["区间下限%"]) <= pct <= float(r["区间上限%"]) else "否"
            r["净值"], r["买入持有基准"] = st["nav"]["value"], st["nav"]["buy_hold_pct"]
            pred_note = f"预测{r['短线方向']} 实际{actual}（{pct:+.2f}%） 方向{r['方向命中']} 幅度{r['幅度命中']}"
    pred_write(a.pred, rows)
    save(a.state, st)
    return {"date": a.date, "pct": pct, "fills": fills, "unfilled": kept, "prediction": pred_note,
            "nav": st["nav"], "cash": st["cash"], "long_shares": st["long"]["shares"], "short_shares": st["short"]["shares"],
            "long_rule_cost": st["long"]["rule_cost"], "short_rule_cost": st["short"]["rule_cost"],
            "short_realized": st["short"]["realized"], "short_trades": st["short"]["trades"]}


def cmd_status(a):
    st = load(a.state)
    rows = pred_read(a.pred)
    done = [r for r in rows if r["实际收盘涨跌幅%"] != ""]
    return {"stock": st["stock"], "rule_version": st["rule_version"], "base": st["base"], "long": st["long"], "short": st["short"],
            "cash": st["cash"], "nav": st["nav"], "last_run": st["last_run"], "last_exec": st["last_exec"],
            "predictions": {"total": len(rows), "verified": len(done),
                            "direction_hits": sum(r["方向命中"] == "是" for r in done),
                            "range_hits": sum(r["幅度命中"] == "是" for r in done),
                            "always_flat_hits": sum(abs(float(r["实际收盘涨跌幅%"])) < 0.6 * float(r["A"] or 1 / 0.6) for r in done) if done else 0}}


def main():
    ap = argparse.ArgumentParser(description="两仓台账与短线预测台账")
    ap.add_argument("cmd", choices=["init", "plan", "review", "predict", "status"])
    ap.add_argument("--state", default="portfolio.json")
    ap.add_argument("--pred", default="predictions.csv")
    # init
    ap.add_argument("--rule-version", default="v3")
    ap.add_argument("--name", default=""); ap.add_argument("--code", default=""); ap.add_argument("--secid", default="")
    ap.add_argument("--long-shares", type=int, default=0); ap.add_argument("--short-shares", type=int, default=0)
    ap.add_argument("--cost", type=float, default=0.0, help="真实成本，仅用于展示")
    ap.add_argument("--long-ref", type=float, default=0.0, help="长线仓规则成本起算价")
    ap.add_argument("--short-ref", type=float, default=0.0, help="短线仓规则成本起算价")
    ap.add_argument("--cash", type=float, default=0.0)
    ap.add_argument("--long-cap", type=int, default=0); ap.add_argument("--short-cap", type=int, default=0)
    ap.add_argument("--base-date"); ap.add_argument("--base-close", type=float)
    ap.add_argument("--fee-long", type=float, default=FEE["long"]); ap.add_argument("--fee-short", type=float, default=FEE["short"])
    # plan / review / predict
    ap.add_argument("--book", choices=["long", "short"]); ap.add_argument("--side", choices=["buy", "sell"])
    ap.add_argument("--shares", type=int); ap.add_argument("--price", type=float); ap.add_argument("--append", action="store_true")
    ap.add_argument("--date"); ap.add_argument("--open", type=float); ap.add_argument("--high", type=float)
    ap.add_argument("--low", type=float); ap.add_argument("--close", type=float)
    ap.add_argument("--direction", choices=["上涨", "震荡", "下跌"])
    ap.add_argument("--p-up", type=float); ap.add_argument("--p-flat", type=float); ap.add_argument("--p-down", type=float)
    ap.add_argument("--S", type=float); ap.add_argument("--lo", type=float); ap.add_argument("--hi", type=float)
    ap.add_argument("--s1", type=float); ap.add_argument("--s2", type=float); ap.add_argument("--r1", type=float); ap.add_argument("--r2", type=float)
    ap.add_argument("--A", type=float, dest="A"); ap.add_argument("--L", type=float); ap.add_argument("--target", type=int)
    ap.add_argument("--long-advice", default=""); ap.add_argument("--short-advice", default=""); ap.add_argument("--note", default="")
    a = ap.parse_args()
    need = {"init": ("base_date", "base_close"), "plan": ("book", "side", "shares"),
            "review": ("date", "open", "high", "low", "close"),
            "predict": ("date", "direction", "p_up", "p_flat", "p_down", "S", "lo", "hi", "s1", "s2", "r1", "r2", "A", "L", "target")}
    missing = [k for k in need.get(a.cmd, ()) if getattr(a, k) in (None, "")]
    if missing:
        sys.exit(f"{a.cmd} 缺少参数：{', '.join('--' + k.replace('_', '-') for k in missing)}")
    if a.cmd == "init" and not (a.name and a.code and a.secid):
        sys.exit("init 需要 --name --code --secid。")
    out = {"init": cmd_init, "plan": cmd_plan, "review": cmd_review, "predict": cmd_predict, "status": cmd_status}[a.cmd](a)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
