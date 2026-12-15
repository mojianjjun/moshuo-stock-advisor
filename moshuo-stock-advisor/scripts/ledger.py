#!/usr/bin/env python3
"""两仓台账（长线仓 + 短线仓）：初始化、挂单、按真实行情回填成交、净值与回撤。仅标准库。

用法（状态文件默认 ./portfolio.json，用 --state 指定）：
  init    初始化：python3 ledger.py init --name 长安汽车 --code 000625 --secid 0.000625
                        --long-shares 10000 --short-shares 10000 --cost 10.18 --cash 21275.26
                        --long-cap 12000 --short-cap 10000 --short-ref 6.76
                        --base-date 2026-12-15 --base-close 6.60
  plan    登记挂单：python3 ledger.py plan --book long --side buy --shares 700 [--price 6.35] [--append]
          不带 --price = 下个交易日开盘价市价单；--append 追加为下一批（默认替换该仓原有挂单）。
  review  回填一日：python3 ledger.py review --date 2026-12-16 --open 6.62 --high 6.70 --low 6.51 --close 6.66
  status  查看状态：python3 ledger.py status

成交规则：市价单按开盘价成交；限价买单 低≤价 成交、价=min(开盘,挂单价)；限价卖单 高≥价 成交、价=max(开盘,挂单价)。
费用：买入成本 = 成交价 × (1+费率)，卖出所得 = 成交价 × (1−费率)；长线 0.5%、短线 0.15%（可用 --fee-long/--fee-short 覆盖）。
同一日期 review 只生效一次（重复 review 同一天直接拒绝），避免重跑任务时重复成交。
"""
import argparse
import json
import sys

FEE = {"long": 0.005, "short": 0.0015}


def load(path):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except FileNotFoundError:
        sys.exit(f"找不到状态文件 {path}，请先 init。")


def save(path, st):
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(st, fp, ensure_ascii=False, indent=2)


def shares_held(st):
    return st["long"]["shares"] + st["short"]["shares"]


def update_nav(st, close):
    assets = st["cash"] + shares_held(st) * close
    nav = assets / st["base"]["assets"]
    nv = st["nav"]
    nv["value"] = round(nav, 6)
    nv["peak"] = max(nv["peak"], nav)
    nv["max_drawdown_pct"] = round((nv["peak"] / nav - 1) * 100, 4)
    nv["assets"] = round(assets, 2)
    nv["buy_hold_pct"] = round((close / st["base"]["close"] - 1) * 100, 4)


def cmd_init(a):
    st = {
        "rule_version": a.rule_version,
        "stock": {"name": a.name, "code": a.code, "secid": a.secid},
        "fee": {"long": a.fee_long, "short": a.fee_short},
        "base": {"date": a.base_date, "close": a.base_close, "assets": round(a.cash + (a.long_shares + a.short_shares) * a.base_close, 2)},
        "long": {"shares": a.long_shares, "cost": a.cost, "rule_cost": a.long_ref, "cap": a.long_cap, "last_trade": None, "pending": []},
        "short": {"shares": a.short_shares, "cost": a.cost, "rule_cost": a.short_ref, "cap": a.short_cap, "last_trade": None, "pending": [], "realized": 0.0, "trades": 0},
        "cash": round(a.cash, 2),
        "nav": {"value": 1.0, "peak": 1.0, "max_drawdown_pct": 0.0},
        "last_run": a.base_date, "last_exec": None,
    }
    update_nav(st, a.base_close)
    save(a.state, st)
    return st


def cmd_plan(a):
    st = load(a.state)
    book = st[a.book]
    order = {"side": a.side, "shares": int(a.shares), "type": "limit" if a.price else "open",
             "price": a.price, "created": a.date or st["last_run"]}
    if not a.append:
        book["pending"] = []
    book["pending"].append(order)
    save(a.state, st)
    return st


def fill(st, book, order, rates):
    """返回成交信息 dict 或 None（未成交）。"""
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
        cost = round(px * n, 2)
        if cost > st["cash"] + 1e-6 or b["shares"] + n > b["cap"]:
            return {"rejected": True, "book": book, "side": "buy", "reason": "现金不足" if cost > st["cash"] + 1e-6 else "超出持仓上限", "shares": n}
        st["cash"] = round(st["cash"] - cost, 2)
        b["rule_cost"] = round(((b.get("rule_cost") or px) * b["shares"] + px * n) / (b["shares"] + n), 4)
        b["shares"] += n
    else:
        px = round(price * (1 - rate), 4)
        got = round(px * n, 2)
        st["cash"] = round(st["cash"] + got, 2)
        if book == "short":
            b["realized"] = round(b["realized"] + (px - (b["rule_cost"] or px)) * n, 2)
            b["trades"] += 1
        b["shares"] -= n
    b["last_trade"] = rates["date"]
    return {"book": book, "side": order["side"], "shares": n, "raw_price": price, "price_with_fee": px, "amount": round(px * n, 2)}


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
    if fills and not any(f.get("rejected") for f in fills):
        st["last_exec"] = a.date
    st["last_run"] = a.date
    update_nav(st, a.close)
    save(a.state, st)
    return {"fills": fills, "unfilled": kept, "nav": st["nav"], "cash": st["cash"],
            "long_shares": st["long"]["shares"], "short_shares": st["short"]["shares"],
            "short_realized": st["short"]["realized"]}


def cmd_status(a):
    st = load(a.state)
    return {"stock": st["stock"], "rule_version": st["rule_version"], "base": st["base"],
            "long": st["long"], "short": st["short"], "cash": st["cash"], "nav": st["nav"],
            "last_run": st["last_run"], "last_exec": st["last_exec"]}


def main():
    ap = argparse.ArgumentParser(description="两仓台账")
    ap.add_argument("cmd", choices=["init", "plan", "review", "status"])
    ap.add_argument("--state", default="portfolio.json")
    ap.add_argument("--rule-version", default="v1")
    ap.add_argument("--name", default=""); ap.add_argument("--code", default=""); ap.add_argument("--secid", default="")
    ap.add_argument("--long-shares", type=int, default=0); ap.add_argument("--short-shares", type=int, default=0)
    ap.add_argument("--cost", type=float, default=0.0, help="真实成本，仅用于展示")
    ap.add_argument("--long-ref", type=float, default=0.0, help="长线仓规则成本起算价（默认同 --cost 之外需显式给）")
    ap.add_argument("--short-ref", type=float, default=0.0, help="短线仓规则参考买入价")
    ap.add_argument("--cash", type=float, default=0.0)
    ap.add_argument("--long-cap", type=int, default=0); ap.add_argument("--short-cap", type=int, default=0)
    ap.add_argument("--base-date", required=False); ap.add_argument("--base-close", type=float, required=False)
    ap.add_argument("--fee-long", type=float, default=FEE["long"]); ap.add_argument("--fee-short", type=float, default=FEE["short"])
    ap.add_argument("--book", choices=["long", "short"]); ap.add_argument("--side", choices=["buy", "sell"])
    ap.add_argument("--shares", type=int); ap.add_argument("--price", type=float); ap.add_argument("--append", action="store_true")
    ap.add_argument("--date"); ap.add_argument("--open", type=float); ap.add_argument("--high", type=float)
    ap.add_argument("--low", type=float); ap.add_argument("--close", type=float)
    a = ap.parse_args()
    if a.cmd == "init" and not (a.base_date and a.base_close):
        sys.exit("init 需要 --base-date 与 --base-close（规则起算日及其收盘价）。")
    if a.cmd == "plan" and not (a.book and a.side and a.shares):
        sys.exit("plan 需要 --book、--side、--shares。")
    if a.cmd == "review" and None in (a.date, a.open, a.high, a.low, a.close):
        sys.exit("review 需要 --date --open --high --low --close。")
    out = {"init": cmd_init, "plan": cmd_plan, "review": cmd_review, "status": cmd_status}[a.cmd](a)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
