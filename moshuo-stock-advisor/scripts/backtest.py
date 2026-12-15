#!/usr/bin/env python3
"""价格类规则回测（粗检）：用历史 K 线检验「趋势/技术面打分 + 阈值」相对买入持有的表现。

用法：python3 backtest.py --secid 0.000625 [--bars 250] [--source auto|eastmoney|tencent]

只能回测由价格和成交量决定的维度（中期趋势、技术面）。消息面、基本面、情绪面历史上拿不到，所以这是粗检，不是对完整规则的证明：
它能回答的是「仅凭价格信号，这套阈值会不会在震荡里被来回打脸、能不能跑赢拿着不动」。
策略（在 score.py 的同一套函数上滚动计算，信号用 t-1 及之前的数据，t 日开盘成交）：
  长线：趋势分 ≥ +0.5 → 满仓；≤ -0.5 → 25%；其余维持。收盘后出信号、次日承受当日变动，费用 0.5%。
  短线：技术分 ≤ -1.0 → 卖一半；≥ +1.0 且收盘 > MA5 → 买一半；仓位只能是 0 / 50% / 100%。费用 0.15%。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_data as fd  # noqa: E402
import score as sc  # noqa: E402


def load_daily(secid, bars, source):
    fd.SECID = secid
    k = fd.kline(101, bars) if source != "tencent" else []
    if not k and source != "eastmoney":
        k = fd.tx_kline(secid, "day", bars)
    return k


def max_dd(equity):
    peak, m = equity[0], 0.0
    for v in equity:
        peak = max(peak, v)
        m = max(m, 1 - v / peak)
    return m * 100


def run_long(daily, warm, fee):
    """长线策略：每日先按前一日持仓承受开盘→收盘变动，再在收盘后调仓（次日生效）。"""
    pos, eq, trades = 1.0, [], 0
    for t in range(warm, len(daily)):
        o, c = daily[t]["open"], daily[t]["close"]
        T, _ = sc.long_trend(daily[:t], sc.weekly_from_daily(daily[:t]))
        target = pos if T is None else (1.0 if T >= 0.5 else 0.25 if T <= -0.5 else pos)
        if t == warm:
            pos = target
            eq.append((1 - fee) * (1 + pos * (c / o - 1)))
            continue
        e = eq[-1] * (1 + pos * (c / o - 1))
        if target != pos:
            e *= (1 - fee * abs(target - pos))
            pos, trades = target, trades + 1
        eq.append(e)
    return dict(ret=(eq[-1] - 1) * 100, mdd=max_dd(eq), trades=trades)


def run_short(daily, warm, fee):
    h, eq, trades, px = 0.0, [], 0, daily[warm]["open"]  # h：短线仓位 0/0.5/1；px：最近一次买入的含费成本
    for t in range(warm, len(daily)):
        o, c = daily[t]["open"], daily[t]["close"]
        if t == warm:
            eq.append(1.0)
            continue
        e = eq[-1] * (1 + h * (c / o - 1))
        TS, _ = sc.short_technical(daily[:t])
        last_close = daily[t - 1]["close"]
        if TS is not None and t + 1 < len(daily):
            if TS <= -1.0 and h > 0:            # 次日开盘卖一半
                o2 = daily[t + 1]["open"]
                e *= 1 + h / 2 * (o2 * (1 - fee) / c - 1)
                h -= 0.5
                trades += 1
            elif TS >= 1.0 and last_close > (sum(x["close"] for x in daily[t - 5:t]) / 5) and h < 1:
                o2 = daily[t + 1]["open"]
                e *= 1 + (1 - h) / 2 * (o2 * (1 + fee) / c - 1)
                h += 0.5
                trades += 1
        eq.append(e)
    return dict(ret=(eq[-1] - 1) * 100, mdd=max_dd(eq), trades=trades)


def main():
    ap = argparse.ArgumentParser(description="价格类规则回测（粗检）")
    ap.add_argument("--secid", default="0.000625")
    ap.add_argument("--bars", type=int, default=250)
    ap.add_argument("--source", choices=["auto", "eastmoney", "tencent"], default="auto")
    ap.add_argument("--fee-long", type=float, default=0.005)
    ap.add_argument("--fee-short", type=float, default=0.0015)
    a = ap.parse_args()
    daily = load_daily(a.secid, a.bars, a.source)
    if len(daily) < 80:
        sys.exit(f"只取到 {len(daily)} 根 K 线，至少需要 80 根。")
    warm = 60
    win = daily[warm:]
    bh = dict(ret=(win[-1]["close"] / win[0]["open"] - 1) * 100,
              mdd=max_dd([x["close"] / win[0]["open"] for x in win]), trades=1)
    res = {"区间": f"{win[0]['date']} ~ {win[-1]['date']}（{len(win)} 个交易日）",
           "买入持有": bh, "长线·趋势规则": run_long(daily, warm, a.fee_long), "短线·技术面规则": run_short(daily, warm, a.fee_short)}
    print(f"价格类规则回测（粗检）secid={a.secid}  {res['区间']}\n")
    print(f"{'策略':<14}{'收益%':>9}{'最大回撤%':>11}{'交易次数':>9}")
    for k in ("买入持有", "长线·趋势规则", "短线·技术面规则"):
        v = res[k]
        print(f"{k:<14}{v['ret']:>9.2f}{v['mdd']:>11.2f}{v['trades']:>9}")
    print("\n注意：只含价格类维度，不含消息面、基本面、情绪面；结果只用于发现阈值是否明显失当，不构成对完整规则的证明。")
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
