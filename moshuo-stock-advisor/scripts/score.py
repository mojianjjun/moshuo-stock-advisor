#!/usr/bin/env python3
"""机械维度算分：从 data/YYYY-MM-DD.json 把能用数字规则定的维度直接算出分数，模型只打需要读懂内容的维度。

用法：python3 score.py data/2026-12-16.json [--valuation valuation.json] [--params params.json] [--out worksheet.md]
输出一张「今日工作表」：已知维度的得分与依据、留给模型的维度、关键价位、超卖标志、买入盈亏比检查。

规则 v3（依据见仓库 docs/design-v3.md）：
  长线 L（模型权重合计 0.55）：估值 35% [脚本] + 基本面趋势 35% [模型] + 催化与风险 20% [模型] + 资金与股东行为 10% [脚本基础分，模型可加减]
          中期趋势不再计分（历史上与 20 日收益反向），只作参考列出。
  短线 S（模型权重合计 0.65）：消息面 50% [模型] + 资金面 20% [脚本基础分] + 市场面 15% [脚本给 A 股部分，模型叠加外盘]
          + 情绪面 10% [模型] + 短期基本面 5% [模型]。技术面不再计分（对次日方向无预测力），只作参考列出。
  短线买入只在两种情况下成立（其余默认不买）：
    E 事件驱动：昨日盘后起出现 params.short.event_buy_categories 类公告，且模型判定为未消化的实质利好（档位 ≥ 中）；
    O 超卖：昨日跌幅 ≤ oversold_pct 且收盘高于近 oversold_min_bars 日最低点。
    买之前做盈亏比检查：止损价 = min(昨收 × (1 − stop_pct), S2)，目标价 = R1；
    (目标 − 昨收) ÷ (昨收 − 止损价) ≥ reward_risk_min 才推「买」，否则写「信号出现但盈亏比不足，不买」。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# 默认参数内置（与 assets/params.example.json 保持一致），部署目录没有 assets/ 时也能运行
DEFAULT_PARAMS_DICT = {'version': 'v3',
 'updated': '2026-12-15',
 'note': '默认值来自 2026-12-15 对长安近 500 个交易日与 390 条公告的回测（oversold_min_bars=0 '
         '表示不加「未破前低」过滤，实测加了更差）；optimize.py 每 10 天按数据复核，通过守卫条件才改写并升小版本号',
 'short': {'oversold_pct': -3.0,
           'oversold_min_bars': 0,
           'stop_pct': 5.0,
           'take_profit_pct': 8.0,
           'reward_risk_min': 2.0,
           'weights': {'消息面': 0.5, '资金面': 0.2, '市场面': 0.15, '情绪面': 0.1, '短期基本面': 0.05},
           'event_buy_categories': ['业绩', '产销'],
           'event_no_buy_categories': ['回购增持', '重组引战股权', '减持解禁']},
 'long': {'weights': {'估值': 0.35, '基本面趋势': 0.35, '催化与风险': 0.2, '资金与股东行为': 0.1},
          'trend_dimension': 'off'},
 'alert': {'price_pct': 3.0, 'price_pct_major': 5.0}}


def clamp(x, lo=-2, hi=2):
    return max(lo, min(hi, x))


def ma(k, n, field="close"):
    return sum(x[field] for x in k[-n:]) / n if len(k) >= n else None


def weekly_from_daily(daily):
    from datetime import date
    wk = []
    for x in daily:
        y, w, _ = date.fromisoformat(x["date"]).isocalendar()
        if wk and wk[-1]["key"] == (y, w):
            b = wk[-1]
            b["close"], b["high"], b["low"] = x["close"], max(b["high"], x["high"]), min(b["low"], x["low"])
        else:
            wk.append({"key": (y, w), "date": x["date"], "close": x["close"], "high": x["high"], "low": x["low"]})
    return wk


# ---------------- 长线 ----------------
def long_valuation(val):
    if not val or val.get("pb_pct") in (None, ""):
        return None, "valuation.json 缺失或无 pb_pct，需搜索后写入"
    p = float(val["pb_pct"])
    s = 2 if p < 20 else 1 if p < 40 else 0 if p < 60 else -1 if p < 80 else -2
    return s, f"PB 近 5 年分位 {p:.0f}%（{val.get('source', '')} {val.get('date', '')}）→ {s:+d}"


def long_trend(daily, weekly):
    """中期趋势：v3 起仅作参考，不计入 L。"""
    if len(daily) < 60:
        return None, f"日线只有 {len(daily)} 根，不足 60 根"
    w = daily[-60:]
    close = daily[-1]["close"]
    hi, lo = max(x["high"] for x in w), min(x["low"] for x in w)
    pos = (close - lo) / (hi - lo) * 100 if hi > lo else 50
    s = 1.5 if pos < 25 else 0.5 if pos < 50 else -0.5 if pos < 75 else -1.5
    why = f"60 日位置 {pos:.0f}%（{lo}~{hi}）→ {s:+.1f}"
    if weekly and len(weekly) >= 30:
        m20, m30 = ma(weekly, 20), ma(weekly, 30)
        n = 0
        for x in reversed(weekly):
            if x["close"] >= m20:
                n += 1
            else:
                break
        if n >= 4:
            s += 0.5
            why += f"；站稳周线MA20 {n} 周 +0.5"
        if weekly[-1]["close"] < m30:
            s -= 0.5
            why += "；周线跌破MA30 -0.5"
        why += f"（周收 {weekly[-1]['close']} / MA20 {m20:.2f} / MA30 {m30:.2f}）"
    return clamp(s), why


def long_capital(data):
    mg, ff, bt = data.get("margin") or [], data.get("fflow") or [], data.get("blocktrade") or []
    if len(mg) < 2 or len(ff) < 1:
        if mg:
            chg = (mg[0]["rzye"] / mg[-1]["rzye"] - 1) * 100 if mg[0].get("rzye") and mg[-1].get("rzye") else 0
            return clamp(1 if chg > 1 else -1 if chg < -1 else 0), f"主力资金缺失，仅按融资：融资余额 {len(mg)} 日 {chg:+.2f}%（{mg[0]['date']} {mg[0]['rzye']/1e8:.2f} 亿）"
        return None, "融资融券与主力资金数据均缺失"
    chg = (mg[0]["rzye"] / mg[-1]["rzye"] - 1) * 100 if mg[0].get("rzye") and mg[-1].get("rzye") else 0
    s = (1 if chg > 1 else -1 if chg < -1 else 0)
    f5 = sum(x["main"] for x in ff[:5])
    s += 1 if f5 > 0 else -1
    prem = [x["premium"] for x in bt if x.get("premium") is not None]
    disc = bool(prem) and sum(prem) / len(prem) <= -3
    if disc:
        s -= 1
    f_txt = f"主力近 {min(5, len(ff))} 日 {f5/1e8:+.2f} 亿" + ("（接口只返回当日，无多日历史）" if len(ff) < 5 else "")
    return clamp(s), f"融资余额 {len(mg)} 日 {chg:+.2f}%（{mg[0]['date']} {mg[0]['rzye']/1e8:.2f} 亿）；{f_txt}；大宗 {len(bt)} 笔" + ("，折价 ≤3% -1" if disc else "")


# ---------------- 短线 ----------------
def short_technical(daily):
    """技术面：v3 起仅作参考，不计入 S。"""
    if len(daily) < 21:
        return None, f"日线只有 {len(daily)} 根，不足 21 根"
    last = daily[-1]
    m5, m20 = ma(daily, 5), ma(daily, 20)
    base = sum(x["vol"] for x in daily[-6:-1]) / 5
    vr = last["vol"] / base if base else None
    s, why = 0, []
    if last["close"] > m5:
        s += 0.5; why.append("收在MA5上 +0.5")
    else:
        s -= 0.5; why.append("收在MA5下 -0.5")
    if m5 > m20:
        s += 0.5; why.append("MA5>MA20 +0.5")
    else:
        s -= 0.5; why.append("MA5<MA20 -0.5")
    if vr and vr > 1.2:
        if last["pct"] > 0:
            s += 0.5; why.append(f"放量上涨 +0.5（量比{vr:.2f}）")
        elif last["pct"] < 0:
            s -= 0.5; why.append(f"放量下跌 -0.5（量比{vr:.2f}）")
    n, sign = 0, 0
    for x in reversed(daily):
        sg = 1 if x["pct"] > 0 else -1 if x["pct"] < 0 else 0
        if sg == 0 or (sign and sg != sign):
            break
        sign, n = sg, n + 1
    if n >= 3:
        s += -1 if sign > 0 else 1
        why.append(f"{'连阳' if sign > 0 else '连阴'} {n} 日 {'-1' if sign > 0 else '+1'}")
    return clamp(s), f"收 {last['close']} / MA5 {m5:.2f} / MA20 {m20:.2f}；" + "，".join(why)


def short_capital(data):
    ff, mg = data.get("fflow") or [], data.get("margin") or []
    r5 = mg[0].get("rzjme5d") if mg else None
    mpart = (0.5 if r5 > 0 else -0.5) if r5 is not None else 0.0
    if not ff:
        if r5 is None:
            return None, "主力资金与融资融券数据均缺失"
        return mpart, f"主力资金缺失（东财封禁或未出），仅按融资：融资净买入 5 日 {r5/1e8:+.2f} 亿 → {mpart:+.1f}"
    s = 0.5 if ff[0]["main"] > 0 else -0.5
    n = 0
    for x in ff:
        if (x["main"] > 0) == (ff[0]["main"] > 0):
            n += 1
        else:
            break
    if n >= 3:
        s += 0.5 if ff[0]["main"] > 0 else -0.5
    return clamp(s + mpart), f"主力当日 {ff[0]['main']/1e8:+.2f} 亿（同向 {n} 日）；融资净买入 5 日 {(r5 or 0)/1e8:+.2f} 亿"


def short_market(data):
    idx = [x["pct"] for x in data.get("market") or [] if x.get("code") in ("000001", "399001", "399006") and x.get("pct") is not None]
    if not idx:
        return None, "大盘指数数据缺失"
    avg = sum(idx) / len(idx)
    s = 1 if avg > 0.5 else 0.5 if avg > 0 else -1 if avg < -0.5 else -0.5
    return s, f"三大指数均值 {avg:+.2f}% → {s:+.1f}"


def levels(daily):
    close = daily[-1]["close"]
    w = daily[-20:]
    cands = {"20日低点": min(x["low"] for x in w), "20日高点": max(x["high"] for x in w)}
    if ma(daily, 20):
        cands["MA20"] = ma(daily, 20)
    if ma(daily, 60):
        cands["MA60"] = ma(daily, 60)
    below = sorted({(round(v, 2), k) for k, v in cands.items() if v < close}, reverse=True)
    above = sorted({(round(v, 2), k) for k, v in cands.items() if v > close})

    def pick(lst, i):
        return f"{lst[i][0]}（{lst[i][1]}）" if len(lst) > i else "—"

    def val(lst, i):
        return lst[i][0] if len(lst) > i else None

    return {"S1": pick(below, 0), "S2": pick(below, 1), "R1": pick(above, 0), "R2": pick(above, 1),
            "S2v": val(below, 1), "R1v": val(above, 0), "low_n": min(x["low"] for x in daily[-250:]),
            "A": round(sum(x["amp"] for x in w) / len(w), 2), "prev_close": close}


def f2(v):
    return "0.00" if abs(v) < 0.005 else f"{v:+.2f}"


def main():
    ap = argparse.ArgumentParser(description="机械维度算分与今日工作表（规则 v3）")
    ap.add_argument("data")
    ap.add_argument("--valuation", default="valuation.json")
    ap.add_argument("--params", default="params.json", help="参数文件；不存在则用 assets/params.example.json")
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true", help="只输出机器可读的 JSON（供 daily.py / monitor 使用）")
    a = ap.parse_args()
    data = json.load(open(a.data, encoding="utf-8"))
    daily = data.get("daily") or []
    if not daily:
        sys.exit("数据文件里没有日K，无法算分。")
    try:
        P = json.load(open(a.params, encoding="utf-8"))
    except (OSError, ValueError):
        P = DEFAULT_PARAMS_DICT
    try:
        val = json.load(open(a.valuation, encoding="utf-8"))
    except (OSError, ValueError):
        val = None
    ps, pl, pa = P["short"], P["long"], P.get("alert", {"price_pct": 3.0, "price_pct_major": 5.0})
    weekly = data.get("weekly") or [{"date": x["date"], "close": x["close"], "high": x["high"], "low": x["low"]} for x in weekly_from_daily(daily)]

    dims_l = {"估值 [脚本]": long_valuation(val), "资金与股东行为 [脚本基础分]": long_capital(data)}
    dims_s = {"资金面 [脚本基础分]": short_capital(data), "市场面 [A股部分]": short_market(data)}
    ref_l = {"中期趋势 [仅参考，v3 不计分]": long_trend(daily, weekly)}
    ref_s = {"技术面 [仅参考，v3 不计分]": short_technical(daily)}
    wl = {k: pl["weights"][k.split(" [")[0]] for k in dims_l}
    ws = {k: ps["weights"][k.split(" [")[0]] for k in dims_s}
    mw_l = sum(v for k, v in pl["weights"].items() if k not in wl)      # 模型维度权重合计
    mw_s = sum(v for k, v in ps["weights"].items() if k not in ws)
    known_l = sum(s * wl[k] for k, (s, _) in dims_l.items() if s is not None)
    known_s = sum(s * ws[k] for k, (s, _) in dims_s.items() if s is not None)
    lv = levels(daily)
    c = lv["prev_close"]

    # 超卖标志与盈亏比检查
    last, nb = daily[-1], int(ps.get("oversold_min_bars", 20))
    low_n = min(x["low"] for x in daily[-nb:]) if nb > 0 else None
    oversold = bool(last["pct"] <= float(ps["oversold_pct"]) and (nb <= 0 or last["close"] > low_n))
    stop = min(round(c * (1 - float(ps["stop_pct"]) / 100), 2), lv["S2v"] if lv["S2v"] is not None else c)
    target = lv["R1v"] if lv["R1v"] is not None else round(c * (1 + float(ps["take_profit_pct"]) / 100), 2)
    rr = (target - c) / (c - stop) if c > stop and target > c else None
    rr_ok = rr is not None and rr >= float(ps["reward_risk_min"])
    res = {"rule_version": P.get("version", "v3"), "prev_close": c, **{k: lv[k] for k in ("S1", "S2", "R1", "R2", "A")},
           "L_known": round(known_l, 3), "S_known": round(known_s, 3), "model_weight_long": mw_l, "model_weight_short": mw_s,
           "oversold_detail": f"昨日 {last['pct']:+.2f}%（阈值 ≤{ps['oversold_pct']}%）" + (f"，且昨收 {c} 高于近 {nb} 日最低 {low_n}" if nb > 0 else "") + "。注意：两年仅约 11 次样本、5 日胜率约 55%，是辅助条件",
           "entry": {"price": c, "stop": stop, "target": target, "reward_risk": round(rr, 2) if rr else None,
                     "reward_risk_ok": rr_ok, "need": float(ps["reward_risk_min"])},
           "event_buy_categories": ps.get("event_buy_categories", []), "event_no_buy_categories": ps.get("event_no_buy_categories", [])}
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return

    miss_l = [k for k, (sc, _) in dims_l.items() if sc is None]
    miss_s = [k for k, (sc, _) in dims_s.items() if sc is None]
    need_up = max(0.0, (0.5 - known_l) / mw_l)
    need_dn = max(0.0, (-0.5 - known_l) / mw_l)
    rows = lambda d: [f"| {k} | {'待补' if sc is None else f'{sc:+.1f}'} | {why} |" for k, (sc, why) in d.items()]  # noqa
    L = [f"# 今日工作表（数据日 {data.get('date')}；规则 {res['rule_version']}；问题项：{data.get('problems') or '无'}；"
         f"数据源：日K {data.get('daily_source', 'eastmoney')}、周K {data.get('weekly_source', 'eastmoney')}）"]
    if data.get("_notes"):
        L.append(f"> 运行提示：{'; '.join(data['_notes'])}")
    try:
        evs = json.load(open(os.path.join(os.path.dirname(os.path.abspath(a.params)), "event_stats.json"), encoding="utf-8"))["rows"]
        ev_txt = "；".join(f"{r['类别']}（近两年 {r['条数']} 条）当日 {r['当日开收%']:+.2f}%、后 5 日 {r['后5日%']:+.2f}%" for r in evs if r["类别"] in res["event_buy_categories"])
    except (OSError, ValueError, KeyError):
        ev_txt = "暂无统计（运行 optimize.py 后生成）"
    L += ["", f"昨收 {c}｜A（20 日日均振幅）= {lv['A']}%｜S1 {lv['S1']}｜S2 {lv['S2']}｜R1 {lv['R1']}｜R2 {lv['R2']}", "",
          "## 短线买入资格（默认不买，满足其一才有资格）", "",
          f"- **E 事件驱动**：昨日盘后至今出现 {'、'.join(res['event_buy_categories'])} 类公告，且你判定为未消化的实质利好（档位 ≥ 中）→ 有资格。事件统计：{ev_txt}。"
          f"{'、'.join(res['event_no_buy_categories'])} 类公告历史上发布后 5 日多为下跌，**只通知、不作买入理由**。",
          f"- **O 超卖**：{'✅ 满足' if oversold else '不满足'} —— {res['oversold_detail']}",
          f"- **盈亏比检查**（按昨收 {c} 买入）：止损 {stop}（昨收 × (1−{ps['stop_pct']}%) 与 S2 取低）、目标 {target}（R1）→ 盈亏比 "
          f"{'**' + f2(rr)[1:] + '**' if rr else '无法计算（目标不高于昨收或止损不低于昨收）'}，要求 ≥ {ps['reward_risk_min']}："
          f"{'通过' if rr_ok else '**不通过，信号出现也不买**'}",
          "", "## 长线仓 L", "", "| 维度 | 得分 | 依据 |", "|---|---|---|", *rows(dims_l), *rows(ref_l), "",
          f"脚本已知部分合计 **{known_l:+.2f}**（{' + '.join(f'{k.split(' ')[0]} {int(w*100)}%' for k, w in wl.items())}；缺失项按 0 计）。",
          f"- 你需要打：基本面趋势 {int(pl['weights']['基本面趋势']*100)}%、催化与风险 {int(pl['weights']['催化与风险']*100)}%，"
          f"可对估值、资金各做 ±0.5 的同业比较 / 股东行为修正。",
          f"- 要达到 L ≥ +0.5（加仓）：你的维度平均需 ≥ **{f2(need_up)}**；要达到 L ≤ -0.5（减仓）：平均需 ≤ **{f2(-need_dn)}**。两者都达不到就是「不动」。",
          *( [f"- 缺失、需你补分：{'、'.join(miss_l)}"] if miss_l else [] ),
          "", "## 短线仓 S", "", "| 维度 | 得分 | 依据 |", "|---|---|---|", *rows(dims_s), *rows(ref_s), "",
          f"脚本已知部分合计 **{known_s:+.2f}**（{' + '.join(f'{k.split(' ')[0]} {int(w*100)}%' for k, w in ws.items())}；缺失项按 0 计）。",
          f"- 你需要打：消息面 {int(ps['weights']['消息面']*100)}%、情绪面 {int(ps['weights']['情绪面']*100)}%、短期基本面 {int(ps['weights']['短期基本面']*100)}%，"
          f"并把隔夜外盘（±1 以内）叠加到市场面。",
          f"- 方向阈值 ±0.5：你的部分需 ≥ **{f2(max(0.0, (0.5 - known_s) / mw_s))}** 才判上涨，≤ **{f2(-max(0.0, (-0.5 - known_s) / mw_s))}** 才判下跌。",
          *( [f"- 缺失、需你补分：{'、'.join(miss_s)}"] if miss_s else [] ),
          "", "## 信号所需的数字", "",
          f"- 区间（以 A={lv['A']}% 计）：上涨 [{0.3*lv['A']:.2f}%, {lv['A']:.2f}%]；下跌 [{-lv['A']:.2f}%, {-0.3*lv['A']:.2f}%]；震荡 [{-0.6*lv['A']:.2f}%, {0.6*lv['A']:.2f}%]",
          "- 短线止损线 / 止盈线：规则成本 × (1 − stop_pct%) / × (1 + take_profit_pct%)，规则成本见 ledger.py status",
          "- 卖出、止盈、清仓信号照 rules.md 执行（分两次）；**买入**只在上面的资格成立且盈亏比通过时才推", ""]
    text = "\n".join(L)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fp:
            fp.write(text + "\n")
    print(text)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
