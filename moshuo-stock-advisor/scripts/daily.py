#!/usr/bin/env python3
"""一键：取数 → 复盘上一交易日 → 机械维度算分，产出今日工作表。之后模型只做需要判断的部分。

用法：python3 daily.py [--dir 工作目录] [--secid 0.000625] [--peers 0.002594,...] [--allow-intraday] [--skip-review]

流程：
  1. fetch_data.py 取硬数据到 <dir>/data/YYYY-MM-DD.json；
  2. 若最后一根日K的日期就是今天（盘中运行），默认丢掉它并提示「应在开盘前运行」，--allow-intraday 才保留；
  3. 若该日K晚于台账的 last_run，用它的开/高/低/收回填成交与净值（ledger.py review，同一日期只生效一次）；
  4. score.py 算出机械维度得分与关键价位，写入 <dir>/worksheet.md 并打印。
退出码：0 正常；1 有数据项缺失（看 worksheet 顶部的问题项）；2 复盘被拒（看 stderr）。
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable


def run(script, *args):
    p = subprocess.run([PY, os.path.join(HERE, script), *map(str, args)], capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def main():
    ap = argparse.ArgumentParser(description="取数 → 复盘 → 工作表")
    ap.add_argument("--dir", default=".", help="工作目录（含 portfolio.json 等）")
    ap.add_argument("--secid", default=None, help="默认读 portfolio.json 的 stock.secid")
    ap.add_argument("--peers", default="0.002594,1.601127,1.600104")
    ap.add_argument("--via", help="经该主机（user@host，ssh 免密）代取东方财富数据；不填则读 <dir>/.fetch_via")
    ap.add_argument("--allow-intraday", action="store_true", help="盘中运行时仍使用当日未走完的 K 线（不建议）")
    ap.add_argument("--skip-review", action="store_true", help="只取数与算分，不回填成交")
    ap.add_argument("--max-age-min", type=int, default=30, help="当日数据文件在此分钟数内直接复用，不重复请求（0 = 总是重新取数）")
    a = ap.parse_args()
    d = os.path.abspath(a.dir)
    today = dt.date.today().isoformat()
    st = None
    sp = os.path.join(d, "portfolio.json")
    if os.path.exists(sp):
        st = json.load(open(sp, encoding="utf-8"))
    secid = a.secid or (st or {}).get("stock", {}).get("secid")
    if not secid:
        sys.exit("找不到 secid：请先 ledger.py init 或用 --secid 指定。")

    path = os.path.join(d, "data", f"{today}.json")
    notes = []
    fresh = False
    if a.max_age_min > 0 and os.path.exists(path):
        try:
            age = (dt.datetime.now() - dt.datetime.fromisoformat(json.load(open(path, encoding="utf-8"))["fetched_at"])).total_seconds()
            fresh = age < a.max_age_min * 60
        except Exception:  # noqa
            fresh = False
    if fresh:
        notes.append(f"复用 {a.max_age_min} 分钟内已取的数据，不重复请求（东方财富对短时多次请求会封 IP）")
    else:
        rc, out, err = run("fetch_data.py", today, "--secid", secid, "--peers", a.peers, "--dir", d, *(["--via", a.via] if a.via else []))
        if rc not in (0, 1):
            sys.exit(f"取数失败：{err[-400:]}")
    data = json.load(open(path, encoding="utf-8"))
    if data.get("daily") and data["daily"][-1]["date"] == today and not data.get("dropped_last"):
      if True:
        if a.allow_intraday:
            notes.append("盘中运行：最后一根是当日未走完的 K 线，均线与量比不可靠")
        else:
            rc, out, err = run("fetch_data.py", today, "--secid", secid, "--peers", a.peers, "--dir", d, "--drop-last", *(["--via", a.via] if a.via else []))
            data = json.load(open(path, encoding="utf-8"))
            data["dropped_last"] = True
            json.dump(data, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            notes.append("盘中运行：已丢掉当日未走完的 K 线；本流程应在开盘前运行")
    last = data["daily"][-1] if data.get("daily") else None
    review = None
    if st and last and not a.skip_review:
        if last["date"] > st["last_run"]:
            rc, out, err = run("ledger.py", "review", "--state", sp, "--pred", os.path.join(d, "predictions.csv"),
                               "--date", last["date"], "--open", last["open"], "--high", last["high"], "--low", last["low"], "--close", last["close"])
            if rc != 0:
                print(err.strip(), file=sys.stderr)
                return 2
            review = json.loads(out)
            notes.append(f"已复盘 {last['date']}")
        else:
            notes.append(f"{last['date']} 已复盘过，跳过")
    if notes:
        data["_notes"] = notes
        json.dump(data, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    rc, out, err = run("score.py", path, "--valuation", os.path.join(d, "valuation.json"), "--params", os.path.join(d, "params.json"), "--out", os.path.join(d, "worksheet.md"))
    if rc != 0:
        sys.exit(f"算分失败：{err[-400:]}")
    print("\n".join(notes))
    if review:
        print("\n== 复盘结果 ==")
        print(json.dumps({k: review[k] for k in ("date", "pct", "fills", "unfilled", "prediction", "nav", "cash", "long_shares", "short_shares", "short_rule_cost", "short_realized")}, ensure_ascii=False, indent=1))
    print("\n== 工作表 ==")
    print(out)
    return 1 if data.get("problems") else 0


if __name__ == "__main__":
    sys.exit(main())
