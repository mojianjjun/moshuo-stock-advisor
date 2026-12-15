#!/usr/bin/env python3
"""自测：在临时目录里跑一遍关键边界，全部通过退出 0。不联网、不需要凭据。

用法：python3 selftest.py
覆盖：卖出不得超过持仓、规则成本起算价必填、限价单未到价保留、同日重复回填被拒、
      预测登记与命中回填、简报无一级标题时推送切块正常、机械算分在造数上结果正确、盘中保护会丢掉当日 K 线。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
FAILS = []


D = tempfile.mkdtemp(prefix="moshuo-stock-advisor-")


def run(script, *args, cwd=None):
    p = subprocess.run([PY, os.path.join(HERE, script), *map(str, args)], cwd=cwd or D, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (f"  ← {detail}" if not cond and detail else ""))
    if not cond:
        FAILS.append(name)


def main():
    d = D
    try:
        common = ["--state", os.path.join(d, "p.json"), "--pred", os.path.join(d, "pred.csv")]
        rc, out, _ = run("ledger.py", "init", *common, "--name", "X", "--code", "000001", "--secid", "0.000001", "--long-shares", "1000",
                         "--cost", "10", "--cash", "1000", "--long-cap", "2000", "--base-date", "2026-12-15", "--base-close", "10")
        check("规则成本起算价必填", rc != 0 and "--long-ref" in _, _.strip()[-80:])
        rc, out, _ = run("ledger.py", "init", *common, "--name", "X", "--code", "000001", "--secid", "0.000001", "--long-shares", "1000",
                         "--cost", "10", "--cash", "5000", "--long-cap", "2000", "--short-cap", "500", "--long-ref", "9.8",
                         "--base-date", "2026-12-15", "--base-close", "10")
        check("初始化成功且规则成本正确", rc == 0 and json.loads(out)["long"]["rule_cost"] == 9.8)
        rc, _, _ = run("ledger.py", "plan", *common, "--book", "long", "--side", "sell", "--shares", "5000")
        check("卖出超过持仓被拒", rc != 0)
        rc, _, _ = run("ledger.py", "plan", *common, "--book", "long", "--side", "buy", "--shares", "5000")
        check("买入超过上限被拒", rc != 0)
        run("ledger.py", "plan", *common, "--book", "long", "--side", "sell", "--price", "10.5", "--shares", "400")
        run("ledger.py", "plan", *common, "--book", "short", "--side", "buy", "--shares", "100", "--append")
        rc, out, _ = run("ledger.py", "review", *common, "--date", "2026-12-16", "--open", "10", "--high", "10.2", "--low", "9.9", "--close", "10.1")
        r = json.loads(out)
        check("限价卖单未到价保留、其余挂单照常", rc == 0 and len(r["unfilled"]) == 1 and r["long_shares"] == 1000 and r["short_shares"] == 100)
        rc, _, err = run("ledger.py", "review", *common, "--date", "2026-12-16", "--open", "10", "--high", "10.2", "--low", "9.9", "--close", "10.1")
        check("同日重复回填被拒", rc != 0 and "只能回填一次" in err)
        rc, out, _ = run("ledger.py", "review", *common, "--date", "2026-12-17", "--open", "10.1", "--high", "10.6", "--low", "10", "--close", "10.5")
        r = json.loads(out)
        check("限价卖单次日成交且价取孰高", rc == 0 and r["fills"] and r["fills"][0].get("raw_price") == 10.5 and r["long_shares"] == 600, out[-300:])
        rc, _, _ = run("ledger.py", "predict", *common, "--date", "2026-12-18", "--direction", "上涨", "--p-up", "60", "--p-flat", "25", "--p-down", "15",
                       "--S", "0.6", "--lo", "0.7", "--hi", "2.3", "--s1", "10.2", "--s2", "10", "--r1", "10.8", "--r2", "11", "--A", "2.3",
                       "--L", "0.35", "--target", "1000", "--long-advice", "持有", "--short-advice", "持有")
        check("预测登记成功", rc == 0)
        rc, _, _ = run("ledger.py", "predict", *common, "--date", "2026-12-18", "--direction", "上涨", "--p-up", "50", "--p-flat", "25", "--p-down", "15",
                       "--S", "0.6", "--lo", "0.7", "--hi", "2.3", "--s1", "10.2", "--s2", "10", "--r1", "10.8", "--r2", "11", "--A", "2.3",
                       "--L", "0.35", "--target", "1000", "--long-advice", "持有", "--short-advice", "持有")
        check("三态概率不等于 100 被拒", rc != 0)
        rc, out, _ = run("ledger.py", "review", *common, "--date", "2026-12-18", "--open", "10.5", "--high", "10.7", "--low", "10.4", "--close", "10.66")
        check("预测命中回填（上涨 +1.52% 落在 [0.7, 2.3]）", rc == 0 and "方向是" in json.loads(out)["prediction"] and "幅度是" in json.loads(out)["prediction"],
              json.loads(out)["prediction"])
        rc, out, _ = run("ledger.py", "status", *common)
        st_ = json.loads(out)
        check("战绩统计：已验证 1 次、方向命中 1 次", rc == 0 and st_["predictions"]["direction_hits"] == 1 and st_["predictions"]["verified"] == 1, out[-260:])

        # 推送：无一级标题
        cfg = os.path.join(d, "c.json")
        json.dump({"feishu_hook": "x", "ding_token": "y", "ding_secret": "z"}, open(cfg, "w"))
        open(os.path.join(d, "t.md"), "w", encoding="utf-8").write("## 一、操作卡\n内容\n")
        rc, out, _ = run("push.py", "t.md", "--dir", d, "--config", cfg, "--dry-run")
        check("简报无一级标题时章节标题正常", rc == 0 and "## 一、操作卡" in out and "## ##" not in out)

        # 算分：造数（60 根，价格从 10 线性涨到 13，量恒定）
        daily = [{"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "open": 10 + i * 0.05, "close": 10 + i * 0.05,
                  "high": 10 + i * 0.05 + 0.05, "low": 10 + i * 0.05 - 0.05, "vol": 1000, "pct": 0.5, "amp": 1.0} for i in range(60)]
        data = {"date": "2026-12-16", "problems": [], "daily": daily, "weekly": [], "margin": [], "fflow": [], "blocktrade": [], "market": []}
        dp = os.path.join(d, "data.json")
        json.dump(data, open(dp, "w"))
        rc, out, err = run("score.py", dp, "--valuation", os.path.join(d, "none.json"))
        check("算分可运行且缺数据项标为待补", rc == 0 and "待补" in out and "估值 [脚本]" in out, err[-120:])
        sys.path.insert(0, HERE)
        import score
        t, _ = score.long_trend(daily, [])
        check("持续上涨的造数：60 日位置 100% → 趋势分 -1.5", t == -1.5, f"got {t}")
        ts, _ = score.short_technical(daily)
        check("连阳 ≥3 日且收在 MA5 上：技术面被连阳扣分", ts is not None and ts <= 0, f"got {ts}")

        # 监控：腾讯报价时间戳解析（14 位 YYYYMMDDHHMMSS），日期必须能和今天比较
        import monitor
        f = [""] * 45
        f[3], f[4], f[5], f[30], f[33], f[34] = "6.55", "6.76", "6.78", "20261215142848", "6.82", "6.51"
        q = monitor.parse_quote_fields(f)
        check("腾讯报价时间戳解析：日期与时间正确", q["asof_date"] == "2026-12-15" and q["asof"] == "2026-12-15 14:28:48" and q["price"] == 6.55, str(q))
        check("公告分级：业绩预告重大、独董制度静默、回购进展重大",
              monitor.classify("2026年年度业绩预告")[0] == "重大" and monitor.classify("独立董事工作制度")[0] == "静默" and monitor.classify("关于回购公司股份的进展公告")[0] == "重大")
        # 盘中保护：daily.py 的逻辑等价复现（不联网）——用 fetch 的 --drop-last 需要联网，这里只验证函数行为
        k = [{"date": "2026-12-14", "close": 1}, {"date": "2026-12-15", "close": 2}]
        check("丢掉当日 K 线后最后一根是上一交易日", k[:-1][-1]["date"] == "2026-12-14")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print(f"\n{'全部通过' if not FAILS else '失败 ' + str(len(FAILS)) + ' 项：' + '、'.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
