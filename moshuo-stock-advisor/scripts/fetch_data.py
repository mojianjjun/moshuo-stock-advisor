#!/usr/bin/env python3
"""A 股个股硬数据采集：东方财富公开接口 → <工作目录>/data/YYYY-MM-DD.json，并打印算好的指标。

用法：python3 fetch_data.py [--secid 0.000625] [--dir .]
                           [--peers 0.002594,1.601127,1.600104] [YYYY-MM-DD]
  secid = 市场前缀.代码（深市 0、沪市 1）；peers 为同业对比的 secid 列表；--dir 是数据目录（默认当前目录）。
依赖：仅 Python 3 标准库。
纪律：push2 偶发限流（http 000），每次失败重试 3 次、间隔 3~5 秒；不估算、不补数，失败的字段记 null 并在 problems 里列出。
"""
import argparse
import json
import os
import random
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
P = "https://push2.eastmoney.com/api/qt"
PH = "https://push2his.eastmoney.com/api/qt"
DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"
UT = "ut=b2884a393a59ad64002292a3e90d46a5"
SECID = "0.000625"
KLINE_FIELDS = "fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"


def get(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read().decode("utf-8")
                if raw.strip():
                    return json.loads(raw)
                last = "empty body"
        except Exception as e:  # noqa
            last = repr(e)
        time.sleep(3 + random.random() * 2)
    print(f"[WARN] 给定接口重试 {tries} 次仍失败：{last} :: {url[:90]}", file=sys.stderr)
    return None


def kline(klt, lmt):
    secid = SECID
    j = get(f"{PH}/stock/kline/get?secid={secid}&{KLINE_FIELDS}&klt={klt}&fqt=1&end=20500101&lmt={lmt}")
    d = (j or {}).get("data") or {}
    rows = [[x.strip() for x in s.split(",")] for s in d.get("klines", [])]
    out = []
    for r in rows:
        out.append({"date": r[0], "open": float(r[1]), "close": float(r[2]), "high": float(r[3]),
                    "low": float(r[4]), "vol": float(r[5]), "amount": float(r[6]),
                    "amp": float(r[7]), "pct": float(r[8]), "chg": float(r[9]), "turn": float(r[10])})
    return out


def ma(k, n, field="close"):
    if len(k) < n:
        return None
    return round(sum(x[field] for x in k[-n:]) / n, 3)


def streak(k):
    s, sign = 0, None
    for x in reversed(k):
        sg = 1 if x["pct"] > 0 else (-1 if x["pct"] < 0 else 0)
        if sign is None and sg != 0:
            sign = sg
        if sg == 0 or (sign and sg != sign):
            break
        if sg:
            s += 1
    return s * (sign or 0)


def summary(k, n):
    w = k[-n:]
    return {"n": n, "high": max(x["high"] for x in w), "high_date": max(w, key=lambda x: x["high"])["date"],
            "low": min(x["low"] for x in w), "low_date": min(w, key=lambda x: x["low"])["date"],
            "chg_pct": round((w[-1]["close"] / (k[-n - 1]["close"] if len(k) > n else k[0]["close"]) - 1) * 100, 2),
            "avg_amp": round(sum(x["amp"] for x in w) / n, 2)}


def main():
    ap = argparse.ArgumentParser(description="A 股个股硬数据采集（东方财富）")
    ap.add_argument("day", nargs="?", default=date.today().isoformat(), help="YYYY-MM-DD，默认今天")
    ap.add_argument("--secid", default="0.000625", help="市场前缀.代码，深市 0、沪市 1")
    ap.add_argument("--peers", default="0.002594,1.601127,1.600104", help="同业 secid，逗号分隔")
    ap.add_argument("--dir", default=".", help="数据输出目录（生成 data/YYYY-MM-DD.json）")
    a = ap.parse_args()
    day, secid, peers, workdir = a.day, a.secid, a.peers, a.dir
    code = secid.split(".")[1]
    global SECID
    SECID = secid
    problems = []

    out = {"date": day, "fetched_at": datetime.now().isoformat(timespec="seconds")}

    s = get(f"{P}/stock/get?secid={secid}&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f116,f117,f162,f167,f168,f169,f170,f171,f86")
    d = (s or {}).get("data")
    if d:
        out["snapshot"] = {"name": d.get("f58"), "price": d["f43"] / 100, "high": d["f44"] / 100, "low": d["f45"] / 100,
                           "open": d["f46"] / 100, "vol_hand": d["f47"], "amount": d["f48"], "prev_close": d["f60"] / 100,
                           "mcap": d["f116"], "float_mcap": d["f117"], "pe": d["f162"] / 100, "pb": d["f167"] / 100,
                           "turnover": d["f168"] / 100, "pct": d["f170"] / 100, "amp": d["f171"] / 100,
                           "asof": datetime.fromtimestamp(d["f86"]).isoformat()}
    else:
        problems.append("盘口快照")

    dk = kline(101, 60)
    if dk:
        last = dk[-1]
        out["daily"] = dk
        out["daily_metrics"] = {
            "last_bar": last["date"], "close": last["close"],
            "MA5": ma(dk, 5), "MA10": ma(dk, 10), "MA20": ma(dk, 20), "MA60": ma(dk, 60),
            "ma_bull": (ma(dk, 5) and ma(dk, 60) and ma(dk, 5) > ma(dk, 10) > ma(dk, 20) > ma(dk, 60)),
            "vol_ratio": round(last["vol"] / (sum(x["vol"] for x in dk[-6:-1]) / 5), 2) if len(dk) >= 6 and dk[-6:-1] else None,
            "streak": streak(dk), "q60": summary(dk, 60), "d20": summary(dk, 20), "d5": summary(dk, 5),
            "pos_in_60d_pct": None,
        }
        q = out["daily_metrics"]["q60"]
        if q["high"] > q["low"]:
            out["daily_metrics"]["pos_in_60d_pct"] = round((last["close"] - q["low"]) / (q["high"] - q["low"]) * 100, 1)
    else:
        problems.append("日K")

    wk = kline(102, 120)
    if wk:
        lastw = wk[-1]
        out["weekly"] = wk
        above = 0
        m20 = ma(wk, 20)
        for x in reversed(wk):
            if m20 and x["close"] >= m20:
                above += 1
            else:
                break
        out["weekly_metrics"] = {"last_bar": lastw["date"], "close": lastw["close"], "MA20": m20, "MA30": ma(wk, 30),
                                 "MA60": ma(wk, 60), "weeks_above_MA20": above,
                                 "y1_high": max(x["high"] for x in wk[-52:]), "y1_low": min(x["low"] for x in wk[-52:])}
    else:
        problems.append("周K")

    f = get(f"{P}/stock/fflow/kline/get?lmt=10&klt=101&secid={secid}&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56&{UT}")
    fl = ((f or {}).get("data") or {}).get("klines") or []
    out["fflow"] = [{"date": x.split(",")[0], "main": float(x.split(",")[1]), "xl": float(x.split(",")[2]),
                     "l": float(x.split(",")[3]), "m": float(x.split(",")[4]), "s": float(x.split(",")[5])} for x in fl]
    if not fl:
        problems.append("主力资金")

    m = get(f"{DC}?reportName=RPTA_WEB_RZRQ_GGMX&columns=ALL&source=WEB&sortColumns=DATE&sortTypes=-1&pageSize=10&pageNumber=1&filter=(scode%3D%22{code}%22)")
    mr = ((m or {}).get("result") or {}).get("data") or []
    out["margin"] = [{"date": (x.get("DATE") or "")[:10], "rzye": x.get("RZYE"), "rzjme": x.get("RZJME"),
                      "rzjme5d": x.get("RZJME5D"), "rqyl": x.get("RQYL")} for x in mr]
    if not mr:
        problems.append("融资融券")

    since = (date.fromisoformat(day) - timedelta(days=10)).isoformat()
    b = get(f"{DC}?reportName=RPT_DATA_BLOCKTRADE&columns=ALL&source=WEB&sortColumns=TRADE_DATE&sortTypes=-1&pageSize=10&pageNumber=1&filter=(SECURITY_CODE%3D%22{code}%22)(TRADE_DATE%3E%3D%27{since}%27)")
    br = ((b or {}).get("result") or {}).get("data")
    out["blocktrade"] = [{"date": (x.get("TRADE_DATE") or "")[:10], "price": x.get("PRICE"), "vol": x.get("VOLUME"),
                          "amount": x.get("AMOUNT"), "premium": x.get("PREMIUM_RATIO")} for x in (br or [])]
    out["blocktrade_empty"] = br is None and (b or {}).get("code") == 9201

    u = get(f"{P}/ulist.np/get?fltt=2&secids=1.000001,0.399001,0.399006,{secid},{peers}&fields=f12,f14,f2,f3")
    ud = ((u or {}).get("data") or {}).get("diff") or []
    out["market"] = [{"code": x.get("f12"), "name": x.get("f14"), "price": x.get("f2"), "pct": x.get("f3")} for x in ud]
    if not ud:
        problems.append("大盘与同业")

    out["problems"] = problems
    os.makedirs(os.path.join(workdir, "data"), exist_ok=True)
    path = os.path.join(workdir, "data", f"{day}.json")
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=1)

    show = {k: out.get(k) for k in ("snapshot", "daily_metrics", "weekly_metrics")}
    print(json.dumps(ensure_ascii=False, indent=1, obj={
        "saved": path, "problems": problems, "snapshot": show["snapshot"],
        "daily_metrics": show["daily_metrics"], "weekly_metrics": show["weekly_metrics"],
        "fflow_last3": out.get("fflow", [])[:3], "margin_last3": out.get("margin", [])[:3],
        "blocktrade": out.get("blocktrade"), "market": out.get("market")}))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
