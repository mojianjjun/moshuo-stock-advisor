#!/usr/bin/env python3
"""A 股个股硬数据采集：东方财富公开接口 → <工作目录>/data/YYYY-MM-DD.json，并打印算好的指标。

用法：python3 fetch_data.py [--secid 0.000625] [--dir .]
                           [--peers 0.002594,1.601127,1.600104] [YYYY-MM-DD]
  secid = 市场前缀.代码（深市 0、沪市 1）；peers 为同业对比的 secid 列表；--dir 是数据目录（默认当前目录）。
依赖：仅 Python 3 标准库。
数据源：默认 auto —— 东方财富失败的项目自动改用腾讯行情（K 线、快照、大盘同业）；融资融券、大宗、主力资金只有东方财富。
换出口：--via root@host（或写在工作目录的 .fetch_via 文件里）后，所有东方财富请求改由该主机用 curl 代为发出，本机不再直连。
        用于本机 IP 被东方财富封禁、或想让每日请求固定从一个住宅/办公宽带出口发出的场景；远端只需 ssh 与 curl。
纪律：push2 偶发限流甚至短时封禁（http 000），每次失败重试 3 次、间隔 3~5 秒；不估算、不补数，仍失败的记入 problems。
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


STATE = {"blocked": False, "cooldown_file": None, "via": None, "via_ok": True, "via_failed": 0}
EM_HOSTS = ("eastmoney.com",)


def ssh_get(url):
    """通过 --via 指定的主机用 curl 取数（远端无需 Python）。失败返回 None。"""
    if not STATE["via_ok"]:
        return None
    import subprocess
    # 远端命令作为单独一个参数交给 ssh，由远端 shell 解析引号；URL 里没有单引号字符
    remote = f"curl -s --max-time 15 -A Mozilla/5.0 '{url}'"
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new", STATE["via"], remote]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"[WARN] 经 {STATE['via']} 取数异常：{e!r}", file=sys.stderr)
        STATE["via_failed"] += 1
        return None
    if p.returncode != 0 or not p.stdout.strip():
        STATE["via_failed"] += 1
        if p.stderr.strip():
            print(f"[WARN] 经 {STATE['via']} 取数失败（{p.stderr.strip()[:120]}）", file=sys.stderr)
        return None
    try:
        return json.loads(p.stdout)
    except ValueError:
        STATE["via_failed"] += 1
        return None
COOLDOWN_SEC = 2 * 3600


def in_cooldown():
    """冷却文件记录的解封时间未到 → True。"""
    try:
        with open(STATE["cooldown_file"]) as fp:
            return time.time() < float(fp.read().strip() or 0)
    except (OSError, ValueError, TypeError):
        return False


def mark_blocked():
    """东方财富 push2 主机对 IP 的封禁表现为：连接建立后立刻被断开、无任何响应。
    这不是偶发限流，重试只会加重，所以只记一次、写冷却时间，本次运行不再访问该主机。"""
    if STATE["blocked"]:
        return
    STATE["blocked"] = True
    print("[WARN] 东方财富 push2 主机疑似封禁本机 IP（建连后秒断、无响应）：本次不再访问，已启用 "
          f"{COOLDOWN_SEC // 60} 分钟冷却，K 线/快照/大盘改用腾讯，主力资金记缺失。", file=sys.stderr)
    if STATE["cooldown_file"]:
        try:
            with open(STATE["cooldown_file"], "w") as fp:
                fp.write(str(time.time() + COOLDOWN_SEC))
        except OSError:
            pass


def get(url, tries=3):
    last = None
    host = url.split("/")[2]
    is_push2 = "push2" in host
    if STATE["via"] and host.endswith(EM_HOSTS):
        for i in range(tries):
            j = ssh_get(url)
            if j is not None:
                if STATE["via_failed"] >= 2:
                    print("[INFO] 中转主机不稳定，后续请求改为本机直连。", file=sys.stderr)
                    STATE["via_ok"] = False
                return j
            if STATE["via_failed"] >= 3:
                STATE["via_ok"] = False
                print("[WARN] 中转主机连续失败，改为本机直连。", file=sys.stderr)
                break
            time.sleep(3 + random.random() * 2)
    for i in range(tries):
        if is_push2 and STATE["blocked"]:
            return None
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read().decode("utf-8")
                if raw.strip():
                    return json.loads(raw)
                last = "empty body"
        except Exception as e:  # noqa
            last = repr(e)
            if is_push2 and time.time() - t0 < 0.5:
                mark_blocked()
                return None
        time.sleep(3 + random.random() * 2)
    print(f"[WARN] 给定接口重试 {tries} 次仍失败：{last} :: {url[:90]}", file=sys.stderr)
    return None


def is_push4_push2(url):
    return "push2" in url.split("/")[2]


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


# ---------- 腾讯行情备用线路 ----------
def tx_symbol(secid):
    return ("sh" if secid.startswith("1.") else "sz") + secid.split(".")[1]


def tx_get(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read().decode("gbk" if "qt.gtimg.cn" in url else "utf-8", errors="replace")
    except Exception as e:  # noqa
        print(f"[WARN] 腾讯行情失败：{e!r}", file=sys.stderr)
        return None


def tx_kline(secid, kind, lmt):
    """腾讯前复权 K 线：[日期, 开, 收, 高, 低, 量(手)] → 与东财同结构。"""
    raw = tx_get(f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={tx_symbol(secid)},{kind},,,{lmt},qfq")
    if not raw:
        return []
    d = json.loads(raw).get("data", {}).get(tx_symbol(secid), {})
    rows = d.get("qfq" + kind) or d.get(kind) or []
    out = []
    for r in rows:
        o, c, h, l, v = (float(x) for x in r[1:6])
        out.append({"date": r[0], "open": o, "close": c, "high": h, "low": l, "vol": v, "amount": 0.0,
                    "amp": round((h - l) / c * 100, 2), "pct": 0.0, "chg": 0.0, "turn": 0.0})
    for i, x in enumerate(out):
        if i:
            x["pct"] = round((x["close"] / out[i - 1]["close"] - 1) * 100, 2)
            x["chg"] = round(x["close"] - out[i - 1]["close"], 3)
        x["amp"] = round((x["high"] - x["low"]) / out[i - 1]["close"] * 100, 2) if i else 0.0
    return out


def tx_quotes(secids):
    """腾讯批量快照。字段按位置：3 价 4 昨收 5 开 6 量(手) 30 时间 32 涨跌幅% 33 高 34 低 38 换手% 44 流通市值(亿) 45 总市值(亿) 46 PB 52 PE(动)。"""
    raw = tx_get("https://qt.gtimg.cn/q=" + ",".join(tx_symbol(x) for x in secids))
    out = []
    for line in (raw or "").splitlines():
        f = line.split("~")
        if len(f) < 53:
            continue
        num = lambda i: float(f[i]) if f[i] not in ("", "-") else None  # noqa
        out.append({"code": f[2], "name": f[1], "price": num(3), "prev_close": num(4), "open": num(5), "high": num(33), "low": num(34),
                    "vol_hand": num(6), "pct": num(32), "turnover": num(38), "pb": num(46), "pe": num(52),
                    "mcap": (num(45) or 0) * 1e8, "float_mcap": (num(44) or 0) * 1e8, "asof": f[30]})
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
    ap.add_argument("--source", choices=["auto", "eastmoney", "tencent"], default="auto", help="数据源；auto 为东财失败时自动切腾讯")
    ap.add_argument("--via", help="经该主机（user@host[:port]，ssh 免密）用 curl 代取东方财富数据；默认读 <dir>/.fetch_via")
    ap.add_argument("--drop-last", action="store_true", help="丢掉最后一根 K 线（盘中运行时当日 K 线未走完，会污染均线与量比）")
    a = ap.parse_args()
    day, secid, peers, workdir = a.day, a.secid, a.peers, a.dir
    code = secid.split(".")[1]
    global SECID
    SECID = secid
    problems = []
    STATE["cooldown_file"] = os.path.join(workdir, "data", ".em_cooldown")
    via = a.via
    if not via:
        try:
            with open(os.path.join(workdir, ".fetch_via"), encoding="utf-8") as fp:
                via = fp.read().strip().splitlines()[0].strip() or None
        except (OSError, IndexError):
            via = None
    STATE["via"] = via
    if via:
        print(f"[INFO] 东方财富请求经 {via} 发出。", file=sys.stderr)
    em_push2 = a.source != "tencent"          # 盘口/日K/周K/主力资金所在主机
    if a.source == "auto" and not via and in_cooldown():   # 有中转时出口 IP 不同，不套用本机冷却
        em_push2 = False
        out["em_cooldown"] = True
        print("[INFO] 东方财富 push2 处于冷却期，直接使用腾讯行情；主力资金记缺失。", file=sys.stderr)
    em_dc = a.source != "tencent"             # 融资融券/大宗所在的 datacenter 主机（封禁时通常仍可用）

    out = {"date": day, "fetched_at": datetime.now().isoformat(timespec="seconds")}

    s = get(f"{P}/stock/get?secid={secid}&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f116,f117,f162,f167,f168,f169,f170,f171,f86") if em_push2 else None
    d = (s or {}).get("data")
    if d:
        dv = lambda k, div=1: (lambda v: None if v in (None, "-", "") else v / div)(d.get(k))  # noqa
        out["snapshot"] = {"name": d.get("f58"), "price": dv("f43", 100), "high": dv("f44", 100), "low": dv("f45", 100),
                           "open": dv("f46", 100), "vol_hand": dv("f47"), "amount": dv("f48"), "prev_close": dv("f60", 100),
                           "mcap": dv("f116"), "float_mcap": dv("f117"), "pe": dv("f162", 100), "pb": dv("f167", 100),
                           "turnover": dv("f168", 100), "pct": dv("f170", 100), "amp": dv("f171", 100),
                           "asof": datetime.fromtimestamp(d["f86"]).isoformat() if d.get("f86") else None}
    else:
        q = tx_quotes([secid])
        if q:
            x = q[0]
            out["snapshot_source"] = "tencent"
            out["snapshot"] = {"name": x["name"], "price": x["price"], "high": x["high"], "low": x["low"], "open": x["open"],
                               "vol_hand": x["vol_hand"], "amount": None, "prev_close": x["prev_close"], "mcap": x["mcap"],
                               "float_mcap": x["float_mcap"], "pe": x["pe"], "pb": x["pb"], "turnover": x["turnover"],
                               "pct": x["pct"], "amp": None, "asof": x["asof"], "source": "tencent"}
        else:
            problems.append("盘口快照")

    dk = kline(101, 61 if a.drop_last else 60) if em_push2 else []
    if not dk and a.source != "eastmoney":
        dk = tx_kline(secid, "day", 60)
        if dk:
            out["daily_source"] = "tencent"
    if dk:
        last = dk[-1]
        out["daily"] = dk
        if a.drop_last and len(dk) > 1:
            dk = dk[:-1]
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

    wk = kline(102, 120) if em_push2 else []
    if not wk and a.source != "eastmoney":
        wk = tx_kline(secid, "week", 120)
        if wk:
            out["weekly_source"] = "tencent"
    if wk:
        lastw = wk[-1]
        out["weekly"] = wk
        if a.drop_last and len(wk) > 1:
            wk = wk[:-1]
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

    f = get(f"{P}/stock/fflow/kline/get?lmt=10&klt=101&secid={secid}&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56&{UT}") if em_push2 else None
    fl = ((f or {}).get("data") or {}).get("klines") or []
    out["fflow"] = [{"date": x.split(",")[0], "main": float(x.split(",")[1]), "xl": float(x.split(",")[2]),
                     "l": float(x.split(",")[3]), "m": float(x.split(",")[4]), "s": float(x.split(",")[5])} for x in fl]
    if not fl:
        problems.append("主力资金")

    m = get(f"{DC}?reportName=RPTA_WEB_RZRQ_GGMX&columns=ALL&source=WEB&sortColumns=DATE&sortTypes=-1&pageSize=10&pageNumber=1&filter=(scode%3D%22{code}%22)") if em_dc else None
    mr = ((m or {}).get("result") or {}).get("data") or []
    out["margin"] = [{"date": (x.get("DATE") or "")[:10], "rzye": x.get("RZYE"), "rzjme": x.get("RZJME"),
                      "rzjme5d": x.get("RZJME5D"), "rqyl": x.get("RQYL")} for x in mr]
    if not mr:
        problems.append("融资融券")

    since = (date.fromisoformat(day) - timedelta(days=10)).isoformat()
    b = get(f"{DC}?reportName=RPT_DATA_BLOCKTRADE&columns=ALL&source=WEB&sortColumns=TRADE_DATE&sortTypes=-1&pageSize=10&pageNumber=1&filter=(SECURITY_CODE%3D%22{code}%22)(TRADE_DATE%3E%3D%27{since}%27)") if em_dc else None
    br = ((b or {}).get("result") or {}).get("data")
    out["blocktrade"] = [{"date": (x.get("TRADE_DATE") or "")[:10], "price": x.get("PRICE"), "vol": x.get("VOLUME"),
                          "amount": x.get("AMOUNT"), "premium": x.get("PREMIUM_RATIO")} for x in (br or [])]
    out["blocktrade_empty"] = br is None and (b or {}).get("code") == 9201

    u = get(f"{P}/ulist.np/get?fltt=2&secids=1.000001,0.399001,0.399006,{secid},{peers}&fields=f12,f14,f2,f3") if em_push2 else None
    ud = ((u or {}).get("data") or {}).get("diff") or []
    out["market"] = [{"code": x.get("f12"), "name": x.get("f14"), "price": x.get("f2"), "pct": x.get("f3")} for x in ud]
    if not ud:
        tq = tx_quotes(["1.000001", "0.399001", "0.399006", secid] + peers.split(","))
        if tq:
            out["market"] = [{"code": x["code"], "name": x["name"], "price": x["price"], "pct": x["pct"]} for x in tq]
            ud = tq
    if not ud:
        problems.append("大盘与同业")

    if STATE["via"]:
        out["via"] = STATE["via"]
    if STATE["via"] and not STATE["via_ok"]:
        out["via_dropped"] = "中转主机失败，部分请求已改本机直连"
    out["problems"] = problems
    os.makedirs(os.path.join(workdir, "data"), exist_ok=True)
    path = os.path.join(workdir, "data", f"{day}.json")
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=1)

    show = {k: out.get(k) for k in ("snapshot", "daily_metrics", "weekly_metrics")}
    print(json.dumps(ensure_ascii=False, indent=1, obj={
        "saved": path, "problems": problems, "via": out.get("via"), "via_dropped": out.get("via_dropped"), "snapshot": show["snapshot"],
        "daily_metrics": show["daily_metrics"], "weekly_metrics": show["weekly_metrics"],
        "fflow_last3": out.get("fflow", [])[:3], "margin_last3": out.get("margin", [])[:3],
        "blocktrade": out.get("blocktrade"), "market": out.get("market")}))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
