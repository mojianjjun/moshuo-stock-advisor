#!/usr/bin/env python3
"""机械维度算分：从 data/YYYY-MM-DD.json 把能用数字规则定的维度直接算出分数，模型只打需要读懂内容的维度。

用法：python3 score.py data/2026-12-16.json [--valuation valuation.json] [--out worksheet.md]
输出一张「今日工作表」：已知维度的得分与依据、留给模型的维度、关键价位、以及「模型维度需要多少分才会越过调仓阈值」。

长线仓 L（权重）：估值 30% [脚本] + 基本面趋势 30% [模型] + 中期趋势 20% [脚本] + 资金与股东行为 10% [脚本基础分，模型可加减] + 催化与风险 10% [模型]
短线仓 S（权重）：消息面 30% [模型] + 资金面 20% [脚本基础分] + 技术面 20% [脚本] + 市场面 15% [脚本给 A 股大盘部分，模型叠加隔夜外盘] + 情绪面 10% [模型] + 短期基本面 5% [模型]
"""
import argparse
import json
import sys


def clamp(x, lo=-2, hi=2):
    return max(lo, min(hi, x))


def ma(k, n, field="close"):
    return sum(x[field] for x in k[-n:]) / n if len(k) >= n else None


def weekly_from_daily(daily):
    """把日线聚合成周线（按 ISO 周取最后收盘、周内最高最低）。"""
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


def long_trend(daily, weekly):
    """中期趋势 20%：60 日位置分位 + 周线 MA20/MA30。"""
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
    """资金与股东行为 10% 的基础分：融资余额 10 日趋势 + 主力近 5 日 + 大宗折价。回购/增减持由模型加减。"""
    mg, ff, bt = data.get("margin") or [], data.get("fflow") or [], data.get("blocktrade") or []
    if len(mg) < 2 or len(ff) < 1:
        return None, "融资融券或主力资金数据缺失"
    s = 0
    chg = (mg[0]["rzye"] / mg[-1]["rzye"] - 1) * 100 if mg[0].get("rzye") and mg[-1].get("rzye") else 0
    s += 1 if chg > 1 else -1 if chg < -1 else 0
    f5 = sum(x["main"] for x in ff[:5])
    s += 1 if f5 > 0 else -1
    prem = [x["premium"] for x in bt if x.get("premium") is not None]
    if prem and sum(prem) / len(prem) <= -3:
        s -= 1
    return clamp(s), f"融资余额 {len(mg)} 日 {chg:+.2f}%（{mg[0]['date']} {mg[0]['rzye']/1e8:.2f} 亿）；主力近 5 日 {f5/1e8:+.2f} 亿；大宗 {len(bt)} 笔" + ("，折价 ≤3% -1" if prem and sum(prem)/len(prem) <= -3 else "")


def long_valuation(val):
    """估值 30%：PB 历史分位。valuation.json = {date, source, pb_pct}（pb_pct 为 0~100）。"""
    if not val or val.get("pb_pct") in (None, ""):
        return None, "valuation.json 缺失或无 pb_pct，需搜索后写入"
    p = float(val["pb_pct"])
    s = 2 if p < 20 else 1 if p < 40 else 0 if p < 60 else -1 if p < 80 else -2
    return s, f"PB 近 5 年分位 {p:.0f}%（{val.get('source', '')} {val.get('date', '')}）→ {s:+d}"


def short_technical(daily):
    """技术面 20%。"""
    if len(daily) < 21:
        return None, f"日线只有 {len(daily)} 根，不足 21 根"
    last = daily[-1]
    m5, m20 = ma(daily, 5), ma(daily, 20)
    vr = last["vol"] / (sum(x["vol"] for x in daily[-6:-1]) / 5) if sum(x["vol"] for x in daily[-6:-1]) else None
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
    """资金面 20% 的基础分：主力当日方向与连续性 + 融资净买入 5 日。主力资金缺失时只用融资，并说明。"""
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
    """市场面 15% 的 A 股部分：三大指数前一日涨跌幅均值。隔夜外盘由模型叠加。"""
    idx = [x["pct"] for x in data.get("market") or [] if x.get("code") in ("000001", "399001", "399006") and x.get("pct") is not None]
    if not idx:
        return None, "大盘指数数据缺失"
    avg = sum(idx) / len(idx)
    s = 1 if avg > 0.5 else 0.5 if avg > 0 else -1 if avg < -0.5 else -0.5
    return s, f"三大指数均值 {avg:+.2f}% → {s:+.1f}"


def levels(daily):
    """S1/S2/R1/R2 与 A：候选项为 20 日高低点、MA20、MA60，取离昨收最近的两档。"""
    close = daily[-1]["close"]
    w = daily[-20:]
    cands = {"20日低点": min(x["low"] for x in w), "20日高点": max(x["high"] for x in w)}
    if ma(daily, 20):
        cands["MA20"] = ma(daily, 20)
    if ma(daily, 60):
        cands["MA60"] = ma(daily, 60)
    below = sorted({(round(v, 2), k) for k, v in cands.items() if v < close}, reverse=True)
    above = sorted({(round(v, 2), k) for k, v in cands.items() if v > close})
    pick = lambda lst, i: f"{lst[i][0]}（{lst[i][1]}）" if len(lst) > i else "—"  # noqa
    return {"S1": pick(below, 0), "S2": pick(below, 1), "R1": pick(above, 0), "R2": pick(above, 1),
            "A": round(sum(x["amp"] for x in w) / len(w), 2), "prev_close": close}


def main():
    ap = argparse.ArgumentParser(description="机械维度算分与今日工作表")
    ap.add_argument("data", help="fetch_data.py 生成的 data/YYYY-MM-DD.json")
    ap.add_argument("--valuation", default="valuation.json", help="估值分位缓存")
    ap.add_argument("--out", help="把工作表写到该 Markdown 文件")
    a = ap.parse_args()
    data = json.load(open(a.data, encoding="utf-8"))
    daily = data.get("daily") or []
    if not daily:
        sys.exit("数据文件里没有日K，无法算分。")
    try:
        val = json.load(open(a.valuation, encoding="utf-8"))
    except (OSError, ValueError):
        val = None
    weekly = data.get("weekly") or [{"date": x["date"], "close": x["close"], "high": x["high"], "low": x["low"]} for x in weekly_from_daily(daily)]
    dims = {
        "long": {"估值 30% [脚本]": long_valuation(val), "中期趋势 20% [脚本]": long_trend(daily, weekly),
                 "资金与股东行为 10% [脚本基础分]": long_capital(data)},
        "short": {"技术面 20% [脚本]": short_technical(daily), "资金面 20% [脚本基础分]": short_capital(data),
                  "市场面 15% [A股部分]": short_market(data)},
    }
    wl = {"估值 30% [脚本]": 0.30, "中期趋势 20% [脚本]": 0.20, "资金与股东行为 10% [脚本基础分]": 0.10}
    ws = {"技术面 20% [脚本]": 0.20, "资金面 20% [脚本基础分]": 0.20, "市场面 15% [A股部分]": 0.15}
    known_l = sum(s * wl[k] for k, (s, _) in dims["long"].items() if s is not None)
    known_s = sum(s * ws[k] for k, (s, _) in dims["short"].items() if s is not None)
    lv = levels(daily)
    # 模型需要补多少分才越过阈值：模型权重合计 长线 0.40（基本面 .30 + 催化 .10），短线 0.45（消息 .30 + 情绪 .10 + 短期基本面 .05）
    need_up = max(0.0, (0.5 - known_l) / 0.40)
    need_dn = max(0.0, (-0.5 - known_l) / 0.40)
    f2 = lambda v: "0.00" if abs(v) < 0.005 else f"{v:+.2f}"  # noqa
    miss_l = [k for k, (sc, _) in dims["long"].items() if sc is None]
    miss_s = [k for k, (sc, _) in dims["short"].items() if sc is None]
    lines = [f"# 今日工作表（数据日 {data.get('date')}，问题项：{data.get('problems') or '无'}；数据源：日K {data.get('daily_source', 'eastmoney')}、周K {data.get('weekly_source', 'eastmoney')}）",
             *( [f"> 盘中运行提示：{'; '.join(data.get('_notes', []))}"] if data.get("_notes") else [] ), "",
             f"昨收 {lv['prev_close']}｜A（20 日日均振幅）= {lv['A']}%｜S1 {lv['S1']}｜S2 {lv['S2']}｜R1 {lv['R1']}｜R2 {lv['R2']}", "",
             "## 长线仓 L", "", "| 维度 | 得分 | 依据 |", "|---|---|---|"]
    for k, (s, why) in dims["long"].items():
        lines.append(f"| {k} | {'待补' if s is None else f'{s:+.1f}'} | {why} |")
    lines += ["", f"脚本已知部分合计 **{known_l:+.2f}**（满分 0.60，缺失项按 0 计）。模型需打：基本面趋势 30%、催化与风险 10%，并对估值/资金各给 ±0.5 的同业与股东行为修正。",
              *( [f"- 缺失、需模型补分：{'、'.join(miss_l)}"] if miss_l else [] ),
              f"- 要达到 L ≥ +0.5（加仓）：模型维度平均需 ≥ **{f2(need_up)}**；要达到 L ≤ -0.5（减仓）：平均需 ≤ **{f2(-need_dn)}**。两者都达不到就是「不动」。", "",
              "## 短线仓 S", "", "| 维度 | 得分 | 依据 |", "|---|---|---|"]
    for k, (s, why) in dims["short"].items():
        lines.append(f"| {k} | {'待补' if s is None else f'{s:+.1f}'} | {why} |")
    lines += ["", f"脚本已知部分合计 **{known_s:+.2f}**（满分 0.55）。模型需打：消息面 30%、情绪面 10%、短期基本面 5%，并把隔夜外盘（±1 以内）叠加到市场面。",
              *( [f"- 缺失、需模型补分：{'、'.join(miss_s)}"] if miss_s else [] ),
              f"- 方向阈值 ±0.5：模型部分需 ≥ **{f2(max(0.0, (0.5 - known_s) / 0.45))}** 才判上涨，≤ **{f2(-max(0.0, (-0.5 - known_s) / 0.45))}** 才判下跌。", "",
              "## 信号所需的数字", "",
              f"- 区间（以 A={lv['A']}% 计）：上涨 [{0.3*lv['A']:.2f}%, {lv['A']:.2f}%]；下跌 [{-lv['A']:.2f}%, {-0.3*lv['A']:.2f}%]；震荡 [{-0.6*lv['A']:.2f}%, {0.6*lv['A']:.2f}%]",
              "- 短线止损线 / 止盈线：用 ledger.py status 输出的 short.rule_cost × 0.95 / × 1.08",
              "- 下一步：模型给各维度打分并写依据 → 合成 L、S → 按 rules.md 出信号 → ledger.py plan / predict"]
    text = "\n".join(lines)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fp:
            fp.write(text + "\n")
    print(text)
    print("\n" + json.dumps({"L_known": round(known_l, 3), "S_known": round(known_s, 3), **lv}, ensure_ascii=False))


if __name__ == "__main__":
    main()
