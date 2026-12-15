#!/usr/bin/env python3
"""参数复核与优化（每 10 天运行一次）：用实测台账 + 历史回测复核参数，证据足够才改写 params.json 并升小版本号。

用法：python3 optimize.py --dir <工作目录> [--secid 0.000625] [--bars 400] [--push] [--dry-run]

做四件事：
  1 实测战绩：ledger 台账里的净值 vs 买入持有、短线累计盈亏、预测命中；
  2 公告事件研究更新：近两年公告按类别统计公告当日与之后 5 日的表现（缓存 1 天）；
  3 超卖/止损/止盈参数的滚动回测：在「训练窗」里挑表现最好的参数，拿到紧随其后的「检验窗」里验证，
     与当前参数对比。只有同时满足守卫条件才采纳：
       - 检验窗里新参数在 ≥ 60% 的窗口不差于当前参数；
       - 检验窗合计收益高于当前参数；
       - 全样本交易次数 ≥ 8（样本太少不许改）；
  4 产出报告 <dir>/optimize-report.md，追加 <dir>/optimize_log.jsonl；--push 时把摘要推送到飞书/钉钉。
不改代码、不改规则结构，只改 params.json 里的数值；每次采纳都升小版本号并写 changelog，可随时回退到上一版。
"""
import argparse
import collections
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_data as fd  # noqa: E402
import score as sc  # noqa: E402
import monitor as mon  # noqa: E402
import push as push_mod  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def load_params(d):
    try:
        return json.load(open(os.path.join(d, "params.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return json.loads(json.dumps(sc.DEFAULT_PARAMS_DICT))


def live_results(d):
    out = {"note": "尚无 portfolio.json"}
    try:
        pf = json.load(open(os.path.join(d, "portfolio.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return out
    out = {"rule_version": pf.get("rule_version"), "days": 0, "nav": pf["nav"].get("value"), "buy_hold_pct": pf["nav"].get("buy_hold_pct"),
           "max_drawdown_pct": pf["nav"].get("max_drawdown_pct"), "short_realized": pf["short"].get("realized"), "short_trades": pf["short"].get("trades"),
           "long_shares": pf["long"]["shares"], "short_shares": pf["short"]["shares"]}
    try:
        rows = list(csv.DictReader(open(os.path.join(d, "predictions.csv"), encoding="utf-8")))
        done = [r for r in rows if r["实际收盘涨跌幅%"] != ""]
        out.update(days=len(rows), verified=len(done), direction_hits=sum(r["方向命中"] == "是" for r in done), range_hits=sum(r["幅度命中"] == "是" for r in done))
    except OSError:
        pass
    return out


def event_study(d, code, org, days=730):
    cache = os.path.join(d, "anns_cache.json")
    anns = None
    if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 86400:
        anns = json.load(open(cache, encoding="utf-8"))
    if anns is None:
        start = (dt.date.today() - dt.timedelta(days=days)).isoformat()
        anns, p = [], 1
        while p <= 60:
            data = urllib.parse.urlencode({"pageNum": p, "pageSize": 30, "column": "szse" if code.startswith(("0", "3")) else "sse", "tabName": "fulltext",
                                           "stock": f"{code},{org}", "seDate": f"{start}~{dt.date.today().isoformat()}", "isHLtitle": "true"}).encode()
            hdr = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded", "Referer": "https://www.cninfo.com.cn/"}
            j = json.loads(urllib.request.urlopen(urllib.request.Request(mon.CNINFO, data=data, headers=hdr), timeout=20).read().decode())
            a = j.get("announcements") or []
            anns += [{"date": dt.datetime.fromtimestamp(x["announcementTime"] / 1000).strftime("%Y-%m-%d"),
                      "title": re.sub(r"<[^>]+>", "", x["announcementTitle"])} for x in a]
            if not a or p >= (j.get("totalpages") or j.get("totalPages") or 1):
                break
            p += 1
            time.sleep(0.4)
        json.dump(anns, open(cache, "w", encoding="utf-8"), ensure_ascii=False)
    return anns


def event_stats(anns, bars):
    idx = {x["date"]: i for i, x in enumerate(bars)}
    n = len(bars)
    by = collections.defaultdict(list)
    for a in anns:
        i = idx.get(a["date"])
        if i is None or i < 1 or i + 5 >= n:
            continue
        _, cat = mon.classify(a["title"])
        by[cat or "一般"].append((bars[i]["close"] / bars[i]["open"] - 1, bars[i + 5]["close"] / bars[i]["open"] - 1))
    rows = []
    for cat, g in sorted(by.items(), key=lambda kv: -len(kv[1])):
        rows.append({"类别": cat, "条数": len(g), "当日开收%": round(sum(x[0] for x in g) / len(g) * 100, 2), "当日为正%": round(sum(x[0] > 0 for x in g) / len(g) * 100),
                     "后5日%": round(sum(x[1] for x in g) / len(g) * 100, 2), "后5日为正%": round(sum(x[1] > 0 for x in g) / len(g) * 100)})
    return rows


def simulate(bars, lo, hi, oversold, stop, tp, hold, fee=0.0015):
    """区间 [lo,hi) 内：出现单日跌幅 ≤ oversold% 的次日开盘买入，之后每日先看止损再看止盈，否则持有 hold 日按收盘卖出。返回 (收益和%, 次数)。"""
    tot, cnt, i = 0.0, 0, max(21, lo)
    while i < hi - 1:
        if bars[i]["pct"] <= oversold:
            e = bars[i + 1]["open"] * (1 + fee)
            sline, tline = e * (1 - stop / 100), e * (1 + tp / 100)
            r = None
            for j in range(i + 1, min(i + 1 + hold, hi, n := len(bars))):
                b = bars[j]
                if j > i + 1 and b["low"] <= sline:
                    r = -stop / 100
                    break
                if j > i + 1 and b["high"] >= tline:
                    r = tp / 100
                    break
            if r is None:
                j = min(i + hold, hi - 1)
                r = bars[j]["close"] * (1 - fee) / e - 1
            tot += r
            cnt += 1
            i += hold  # 持有期内不重复开仓
        else:
            i += 1
    return tot * 100, cnt


def walk_forward(bars, cur, grid):
    """滚动：训练窗 250 根挑参数，检验窗 50 根验证。"""
    n, step, train, test = len(bars), 50, 250, 50
    folds = []
    for s in range(train, n - 1, step):
        tr_lo, tr_hi, te_lo, te_hi = max(0, s - train), s, s, min(s + test, n)
        best, best_r = None, -1e9
        for g in grid:
            r, c = simulate(bars, tr_lo, tr_hi, *g)
            if c >= 5 and r > best_r:
                best, best_r = g, r
        if best is None:
            continue
        new_r, new_c = simulate(bars, te_lo, te_hi, *best)
        old_r, old_c = simulate(bars, te_lo, te_hi, *cur)
        folds.append({"窗口": f"{bars[te_lo]['date']}~{bars[te_hi-1]['date']}", "训练最优": best, "新参数收益%": round(new_r, 2), "新参数次数": new_c,
                      "当前参数收益%": round(old_r, 2), "当前参数次数": old_c})
    return folds


def main():
    ap = argparse.ArgumentParser(description="参数复核与优化")
    ap.add_argument("--dir", default=".")
    ap.add_argument("--secid", default=None)
    ap.add_argument("--bars", type=int, default=400)
    ap.add_argument("--push", action="store_true", help="把摘要推送到飞书/钉钉")
    ap.add_argument("--dry-run", action="store_true", help="只出报告，不改写 params.json")
    a = ap.parse_args()
    d = os.path.abspath(a.dir)
    pf = json.load(open(os.path.join(d, "portfolio.json"), encoding="utf-8")) if os.path.exists(os.path.join(d, "portfolio.json")) else {}
    secid = a.secid or pf.get("stock", {}).get("secid", "0.000625")
    code = pf.get("stock", {}).get("code", "000625")
    P = load_params(d)
    fd.SECID = secid
    bars = fd.kline(101, a.bars) or fd.tx_kline(secid, "day", a.bars)
    if len(bars) < 300:
        sys.exit(f"只取到 {len(bars)} 根 K 线，至少 300 根。")
    today = dt.date.today().isoformat()
    bars = [b for b in bars if b["date"] < today] or bars[:-1]   # 去掉当日未走完的 K 线

    live = live_results(d)
    ps = P["short"]
    cur = (float(ps["oversold_pct"]), float(ps["stop_pct"]), float(ps["take_profit_pct"]), 10)
    grid = [(o, s, t, h) for o in (-2, -3, -4, -5) for s in (3, 5, 7) for t in (5, 8, 12, 20) for h in (5, 10)]
    folds = walk_forward(bars, cur, grid)
    # 守卫：用什么参数作为「新参数」候选？取各训练窗里被选中次数最多的一组
    cnt = collections.Counter(tuple(f["训练最优"]) for f in folds)
    cand, cand_n = (cnt.most_common(1)[0] if cnt else (cur, 0))
    new_tot = old_tot = new_cnt = 0
    not_worse = 0
    idx = {b["date"]: i for i, b in enumerate(bars)}
    for f in folds:
        d0, d1 = f["窗口"].split("~")
        lo, hi = idx[d0], idx[d1] + 1
        nr, nc = simulate(bars, lo, hi, *cand)
        orr, oc = simulate(bars, lo, hi, *cur)
        new_tot += nr; old_tot += orr; new_cnt += nc
        not_worse += nr >= orr - 1e-9
    share = not_worse / len(folds) if folds else 0
    adopt = (not a.dry_run) and folds and cand != cur and share >= 0.6 and new_tot > old_tot and new_cnt >= 8
    full_new = simulate(bars, 0, len(bars), *cand)
    full_old = simulate(bars, 0, len(bars), *cur)

    org = mon.resolve_org(code, os.path.join(d, "cninfo_org.json"))
    ev = event_stats(event_study(d, code, org), bars)
    json.dump({"updated": today, "rows": ev}, open(os.path.join(d, "event_stats.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    version = P.get("version", "v3")
    changelog = P.get("changelog", [])
    if adopt:
        major, _, minor = version.partition(".")
        version = f"{major}.{int(minor or 0) + 1}"
        ps["oversold_pct"], ps["stop_pct"], ps["take_profit_pct"] = cand[0], cand[1], cand[2]
        changelog.append({"date": today, "version": version, "change": f"超卖阈值 {cur[0]}→{cand[0]}%，止损 {cur[1]}→{cand[1]}%，止盈 {cur[2]}→{cand[2]}%",
                          "evidence": f"滚动检验 {len(folds)} 窗，不差于旧参数 {not_worse} 窗，合计 {new_tot:+.1f}% vs {old_tot:+.1f}%，交易 {new_cnt} 次"})
        P.update(version=version, updated=today, changelog=changelog)
        json.dump(P, open(os.path.join(d, "params.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    lines = [f"# 参数复核报告（{today}，规则 {P.get('version')}）", "",
             "## 一、实测战绩", "", "| 项 | 值 |", "|---|---|"] + [f"| {k} | {v} |" for k, v in live.items()] + [
             "", "## 二、公告事件研究（近两年）", "", "| 类别 | 条数 | 当日开→收 | 当日为正 | 后 5 日 | 后 5 日为正 |", "|---|---|---|---|---|---|"]
    lines += [f"| {r['类别']} | {r['条数']} | {r['当日开收%']:+.2f}% | {r['当日为正%']:.0f}% | {r['后5日%']:+.2f}% | {r['后5日为正%']:.0f}% |" for r in ev]
    lines += ["", "## 三、超卖策略参数的滚动检验", "",
              f"当前参数：跌幅 ≤ {cur[0]}%、止损 {cur[1]}%、止盈 {cur[2]}%；全样本收益 {full_old[0]:+.1f}%（{full_old[1]} 次）。",
              f"候选参数：跌幅 ≤ {cand[0]}%、止损 {cand[1]}%、止盈 {cand[2]}%；全样本收益 {full_new[0]:+.1f}%（{full_new[1]} 次）；在 {cand_n}/{len(folds)} 个训练窗里被选中。", "",
              "| 检验窗 | 新参数收益 | 次数 | 当前参数收益 | 次数 |", "|---|---|---|---|---|"]
    lines += [f"| {f['窗口']} | {f['新参数收益%']:+.2f}% | {f['新参数次数']} | {f['当前参数收益%']:+.2f}% | {f['当前参数次数']} |" for f in folds]
    lines += ["", "## 四、结论", "",
              (f"**已采纳候选参数**，规则版本 {version}：不差于旧参数的检验窗 {not_worse}/{len(folds)}，合计 {new_tot:+.1f}% vs {old_tot:+.1f}%，交易 {new_cnt} 次。"
               if adopt else
               f"**维持当前参数**。" + ("候选与当前相同。" if cand == cur else
               f"候选未通过守卫：不差于旧参数的检验窗 {not_worse}/{len(folds)}（需 ≥60%），合计 {new_tot:+.1f}% vs {old_tot:+.1f}%，交易 {new_cnt} 次（需 ≥8）。")),
              "", "样本只有一只股票、一段以跌为主的行情；滚动检验只能防止明显失当，不能证明策略有效。短线买入仍以事件驱动与盈亏比检查为主，超卖只是辅助。"]
    report = "\n".join(lines)
    open(os.path.join(d, "optimize-report.md"), "w", encoding="utf-8").write(report + "\n")
    with open(os.path.join(d, "optimize_log.jsonl"), "a", encoding="utf-8") as fp:
        fp.write(json.dumps({"date": today, "adopt": adopt, "version": version, "cand": cand, "cur": cur, "not_worse": not_worse, "folds": len(folds),
                             "new_tot": round(new_tot, 2), "old_tot": round(old_tot, 2), "new_cnt": new_cnt}, ensure_ascii=False) + "\n")
    print(report)
    if a.push:
        res = push_mod.send_text(push_mod.cfg(os.path.join(d, "config.json")), "长安汽车参数复核",
                                 f"{today} 每 10 日参数复核：{'已采纳新参数，规则 ' + version if adopt else '维持当前参数 ' + version}。\n"
                                 f"实测：净值 {live.get('nav')}（买入持有 {live.get('buy_hold_pct')}%），短线累计 {live.get('short_realized')}，已验证 {live.get('verified', 0)} 次。\n"
                                 f"滚动检验：不差于旧参数 {not_worse}/{len(folds)} 窗，合计 {new_tot:+.1f}% vs {old_tot:+.1f}%。\n完整报告：changan/optimize-report.md")
        print("推送", [(k, ok) for k, ok, _ in res])
    return 0


if __name__ == "__main__":
    sys.exit(main())
