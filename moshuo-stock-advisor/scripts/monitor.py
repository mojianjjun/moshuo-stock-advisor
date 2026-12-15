#!/usr/bin/env python3
"""盘中与全天候监控：轮询实时报价与巨潮公告，命中才推送。常驻运行，不依赖模型，零模型额度。

用法：python3 monitor.py --dir <工作目录> [--config <工作目录>/config.json] [--once] [--test]
  --once  只检查一轮就退出（调试、或放进 cron）
  --test  启动时发一条「监控已启动」的测试消息

监控内容：
  1 新公告（巨潮资讯，交易时段每 4 分钟、其余时间每 10 分钟）：按标题关键词分三级
      【重大】业绩/预告/产销/增减持/回购/重组/停牌/问询/处罚 等 → 立即推送，并附该类公告的历史表现
      【普通】其余实质性公告 → 推送            【静默】制度、章程、议事规则、独立董事会议等 → 不推送
  2 价格异动（交易时段每 60 秒，腾讯实时报价）：较昨收涨/跌超过 alert.price_pct%（默认 3%）推送一次，
      超过 alert.price_pct_major%（默认 5%）再推一次；每个档位每个方向每天最多一条。
  3 止损线：portfolio.json 里短线仓有持仓时，价格 ≤ 规则成本 × (1 − stop_pct%) → 当天推送一次。
状态存在 <dir>/monitor_state.json（已见公告、当日已触发的提醒、心跳），日志在 <dir>/monitor.log。
非交易时段价格不监控；节假日凭报价时间戳不是当天自动跳过。
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import push as push_mod  # noqa: E402

CNINFO = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
MAJOR = [("业绩", r"业绩预告|业绩快报|业绩|预盈|预亏|亏损|扭亏|季度报告|半年度报告|年度报告|审计报告"),
         ("产销", r"产销|销量|月度|快报"),
         ("增减持", r"减持|增持|解禁|限售"),
         ("回购", r"回购"),
         ("重组引战", r"重组|收购|重大资产|转让|挂牌|增资|引入|发行|定增|认购|停牌|复牌|终止|被否|撤回"),
         ("经营", r"中标|合同|战略合作|协议|订单|投资|建设|投产"),
         ("监管", r"问询|监管|处罚|立案|警示|风险提示|更正|补充")]
SILENT = re.compile(r"制度|工作规则|议事规则|章程|独立董事专门会议|法律意见|见证意见|核查意见|社会责任|可持续|ESG|报告书摘要$")
# 历史表现（2024-11~2026-12 长安 390 条公告的事件研究，见 docs/design-v3.md）
HIST = {"业绩": "历史上该类公告当日开→收为正、之后 5 日不明（样本不足 10 条）", "产销": "历史上当日与之后 5 日均无明显方向",
        "回购": "历史上该类公告后 5 日平均 -1.6%，仅 30% 为正", "增减持": "历史上该类公告后 5 日平均 -1.9%，仅 25% 为正",
        "重组引战": "历史上该类公告后 5 日平均 -1.7%，仅 24% 为正"}


def hist_lines(workdir):
    """公告类别的历史表现：优先用 optimize.py 落盘的 event_stats.json，否则用内置的 2026-12 研究结果。"""
    try:
        rows = json.load(open(os.path.join(workdir, "event_stats.json"), encoding="utf-8"))["rows"]
        return {r["类别"]: f"近两年 {r['条数']} 条：公告当日开→收平均 {r['当日开收%']:+.2f}%（{r['当日为正%']:.0f}% 为正），之后 5 日 {r['后5日%']:+.2f}%（{r['后5日为正%']:.0f}% 为正）" for r in rows}
    except (OSError, ValueError, KeyError):
        return dict(HIST)


def now():
    return dt.datetime.now()


def log(path, msg):
    line = f"{now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    try:
        if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as fp:
            fp.write(line + "\n")
    except OSError:
        pass


def parse_quote_fields(f):
    """腾讯报价按 ~ 分隔：3 现价 4 昨收 5 开 33 高 34 低 30 时间戳（YYYYMMDDHHMMSS，14 位）。"""
    ts = f[30]
    return {"price": float(f[3]), "prev_close": float(f[4]), "open": float(f[5]), "high": float(f[33]), "low": float(f[34]),
            "asof": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}:{ts[12:14]}", "asof_date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"}


def tx_quote(secid):
    sym = ("sh" if secid.startswith("1.") else "sz") + secid.split(".")[1]
    req = urllib.request.Request(f"https://qt.gtimg.cn/q={sym}", headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=10).read().decode("gbk", "replace")
    f = raw.split("~")
    if len(f) < 45:
        raise RuntimeError("腾讯报价格式异常")
    return parse_quote_fields(f)


def resolve_org(code, cache_path):
    """巨潮的 orgId 不能由代码推出（000625 → gssz0000625），从其股票列表解析并缓存。"""
    try:
        c = json.load(open(cache_path, encoding="utf-8"))
        if code in c:
            return c[code]
    except (OSError, ValueError):
        c = {}
    req = urllib.request.Request("https://www.cninfo.com.cn/new/data/szse_stock.json",
                                 headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.cninfo.com.cn/"})
    j = json.loads(urllib.request.urlopen(req, timeout=40).read().decode())
    for x in j.get("stockList") or []:
        c[x.get("code")] = x.get("orgId")
    json.dump(c, open(cache_path, "w", encoding="utf-8"))
    return c.get(code)


def cninfo_latest(code, org, size=15):
    data = urllib.parse.urlencode({"pageNum": 1, "pageSize": size, "column": "szse" if code.startswith(("0", "3")) else "sse",
                                   "tabName": "fulltext", "stock": f"{code},{org}", "isHLtitle": "true"}).encode()
    hdr = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded", "Referer": "https://www.cninfo.com.cn/"}
    j = json.loads(urllib.request.urlopen(urllib.request.Request(CNINFO, data=data, headers=hdr), timeout=15).read().decode())
    return [{"id": str(a["announcementId"]), "title": re.sub(r"<[^>]+>", "", a["announcementTitle"]),
             "date": dt.datetime.fromtimestamp(a["announcementTime"] / 1000).strftime("%Y-%m-%d"),
             "url": "http://static.cninfo.com.cn/" + (a.get("adjunctUrl") or "")} for a in (j.get("announcements") or [])]


def classify(title):
    for name, pat in MAJOR:
        if re.search(pat, title):
            return "重大", name
    if SILENT.search(title):
        return "静默", ""
    return "普通", ""


def is_trading_time(t):
    return t.weekday() < 5 and (dt.time(9, 15) <= t.time() <= dt.time(15, 0, 30))


def main():
    ap = argparse.ArgumentParser(description="盘中与全天候监控")
    ap.add_argument("--dir", default=".", help="工作目录")
    ap.add_argument("--config", help="凭据文件，默认 <dir>/config.json")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    d = os.path.abspath(a.dir)
    cfgp = a.config or os.path.join(d, "config.json")
    stp = os.path.join(d, "monitor_state.json")
    logp = os.path.join(d, "monitor.log")
    try:
        st = json.load(open(stp, encoding="utf-8"))
    except (OSError, ValueError):
        st = {"seen": [], "price": {}, "first_run": True}
    try:
        pf = json.load(open(os.path.join(d, "portfolio.json"), encoding="utf-8"))
    except (OSError, ValueError):
        pf = None
    try:
        P = json.load(open(os.path.join(d, "params.json"), encoding="utf-8"))
    except (OSError, ValueError):
        P = {"alert": {"price_pct": 3.0, "price_pct_major": 5.0}, "short": {"stop_pct": 5.0}}
    code = (pf or {}).get("stock", {}).get("code", "000625")
    secid = (pf or {}).get("stock", {}).get("secid", "0.000625")
    try:
        org = resolve_org(code, os.path.join(d, "cninfo_org.json"))
    except Exception as e:  # noqa
        org = None
        log(logp, f"巨潮 orgId 解析失败：{e!r}")
    if not org:
        log(logp, "无 orgId，公告监控不可用；价格监控继续")
    c = push_mod.cfg(cfgp)
    seen = set(st.get("seen", []))
    HL = hist_lines(d)
    last_ann = 0.0
    if a.test:
        res = push_mod.send_text(c, "长安汽车盘中监控", f"监控已启动（{now():%m-%d %H:%M}）。盘中每分钟查价格、每 4 分钟查公告，有重大消息会立即推送。")
        log(logp, f"测试消息 {res}")

    def alert(title, text):
        res = push_mod.send_text(c, title, text)
        log(logp, f"推送[{title}] " + " ".join(f"{k}={'ok' if ok else 'FAIL ' + str(r)[:80]}" for k, ok, r in res))
        return all(ok for _, ok, _ in res)

    while True:
        t = now()
        today = t.strftime("%Y-%m-%d")
        if st["price"].get("date") != today:
            st["price"] = {"date": today, "up": [], "down": [], "stop": False}
        try:
            # ---- 公告 ----
            interval = 240 if is_trading_time(t) else 600
            if org and (time.time() - last_ann >= interval or st.get("first_run")):
                anns = cninfo_latest(code, org)
                fresh = [x for x in anns if x["id"] not in seen]
                if st.get("first_run"):
                    seen.update(x["id"] for x in anns)
                    st["first_run"] = False
                    log(logp, f"公告基线建立：{len(anns)} 条，最新「{anns[0]['title'][:30] if anns else '-'}」")
                else:
                    for x in fresh:
                        seen.add(x["id"])
                        lvl, cat = classify(x["title"])
                        if lvl == "静默":
                            log(logp, f"静默公告 {x['date']} {x['title'][:40]}")
                            continue
                        tag = "【重大公告】" if lvl == "重大" else "【公告】"
                        hist = ("\n历史表现：" + HL[cat]) if cat in HL else ""
                        alert(f"{tag}{x['date']}", f"{x['title']}\n类别：{cat or '一般'}{hist}\n{x['url']}")
                last_ann = time.time()
            # ---- 价格 ----
            if is_trading_time(t):
                q = tx_quote(secid)
                if q["asof_date"] == today:
                    pct = (q["price"] / q["prev_close"] - 1) * 100
                    p1, p2 = float(P["alert"]["price_pct"]), float(P["alert"]["price_pct_major"])
                    for lvl, th in (("3%", p1), ("5%", p2)):
                        if abs(pct) >= th and lvl not in st["price"]["up" if pct > 0 else "down"]:
                            (st["price"]["up"] if pct > 0 else st["price"]["down"]).append(lvl)
                            alert(f"【股价异动】{'上涨' if pct > 0 else '下跌'} {pct:+.2f}%",
                                  f"现价 {q['price']}（昨收 {q['prev_close']}，开 {q['open']}，高 {q['high']}，低 {q['low']}）\n时间 {q['asof']}")
                    sp = (pf or {}).get("short") if pf else None
                    if sp and sp.get("shares", 0) > 0 and sp.get("rule_cost") and not st["price"]["stop"]:
                        stop_line = sp["rule_cost"] * (1 - float(P["short"]["stop_pct"]) / 100)
                        if q["price"] <= stop_line:
                            st["price"]["stop"] = True
                            alert("【止损线】短线仓", f"现价 {q['price']} 已跌破止损线 {stop_line:.2f}（规则成本 {sp['rule_cost']} × (1−{P['short']['stop_pct']}%)）。\n按规则应卖出，是否下单由你决定。")
        except Exception as e:  # noqa
            log(logp, f"本轮异常 {e!r}")
        st["heartbeat"] = now().isoformat(timespec="seconds")
        st["seen"] = sorted(seen)[-400:]
        json.dump(st, open(stp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        if a.once:
            break
        time.sleep(60 if is_trading_time(now()) else 120)


if __name__ == "__main__":
    main()
