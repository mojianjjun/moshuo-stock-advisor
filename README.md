# moshuo-stock-advisor

A 股单只股票的每日情报与持仓建议技能：**长线仓**按五维分决定拿多少，**短线仓**按六维分决定今天动不动。给 Claude Code、DeepSeek Harness、Codex 等任何能执行 shell 的 Agent 用，也可以配成每日定时任务。

## 它解决什么

手工做持仓决策时常见三种亏法：被浮亏绑架舍不得动、被一两天的涨跌来回甩、凭感觉进出却从没验证过自己的方法。这个技能把决策拆成三件可检查的事：

- **该拿多少**：估值、基本面、中期趋势、资金、催化五个维度打分，中性就不动，只有明显偏多或偏空才分批调仓；另设四条「逻辑破坏」条件，触发即离场。
- **今天动不动**：短线分给出当日方向、区间、支撑压力，按固定优先级产出持有 / 卖出 / 止盈 / 买回 / 清仓信号，分两次进出，含止损止盈和 T+1。
- **默认不买**：长安过去 500 个交易日里，无脑开盘买入的胜率只有 44%、扣费后为负。所以买入必须同时满足「业绩/产销类未消化利好，或单日大跌后的超卖」和「盈亏比 ≥ 2」，其余日子明确告诉你不买。
- **重大消息及时通知**：`monitor.py` 常驻轮询巨潮公告与实时报价，重大公告秒级到分钟级推送，股价异动、跌破止损线即时提醒。回购、增持、重组类公告历史上发布后多为下跌，只通知、不当买入理由。
- **方法到底行不行**：成交按次日真实开盘价回填，净值对比同期买入持有，记录最大回撤与短线累计盈亏。攒够 20 个交易日再评估，不许中途改规则。

能算的分数交给脚本：估值分位、均线趋势、量价、资金、大盘这些有明确数字规则的维度由 `score.py` 直接算出，模型只打需要读懂内容的消息面、基本面、情绪面，避免同一组数据两次打出不同的分、在调仓阈值附近来回翻。

## 安装

把 `moshuo-stock-advisor/` 放进你的技能目录即可，例如：

```bash
git clone git@github.com:mojianjjun/moshuo-stock-advisor.git
cp -r moshuo-stock-advisor/moshuo-stock-advisor ~/.claude/skills/
```

只依赖 Python 3 标准库，不需要安装任何包。

## 快速开始

在一个专属目录里初始化：

```bash
mkdir my-stock && cd my-stock
S=~/.claude/skills/moshuo-stock-advisor/scripts
python3 $S/ledger.py init --name 某某股份 --code 000000 --secid 0.000000 \
  --long-shares 1000 --short-shares 1000 --cost 12.5 --cash 50000 \
  --long-cap 2000 --short-cap 1000 --long-ref 11.8 --short-ref 11.8 \
  --base-date 2026-12-15 --base-close 11.8
```

开盘前一键完成取数、复盘、算分：

```bash
python3 $S/daily.py --dir .          # → data/、worksheet.md，并回填昨日成交与预测命中
python3 $S/selftest.py                # 不联网自测，16 项
```

然后对 Agent 说「按 moshuo-stock-advisor 跑今天的持仓建议」，它读取 `worksheet.md`，补完需要判断的维度，筛消息，出两仓信号，写简报并推送。

脚本一览：

| 脚本 | 作用 |
|---|---|
| `daily.py` | 一键：取数 → 盘中保护 → 回填上一交易日 → 算分，产出今日工作表 |
| `fetch_data.py` | 盘口、日K、周K、主力资金、融资融券、大宗、大盘同业；东方财富失败自动切腾讯 |
| `score.py` | 机械维度算分、S1/S2/R1/R2 与日均振幅，告诉模型还差多少分越过阈值 |
| `ledger.py` | 两仓台账与预测台账：初始化、挂单、真实行情回填、净值回撤、命中统计 |
| `monitor.py` | 常驻监控：巨潮公告 + 实时报价 + 止损线，命中才推送（不需要模型） |
| `optimize.py` | 每 10 天的参数复核：实测战绩、公告事件研究、滚动回测，带守卫条件 |
| `backtest.py` | 价格类规则回测（粗检），对比买入持有 |
| `push.py` | 简报按章节切块推送飞书与钉钉（加签），全量不删内容 |

推送需要 `config.json`（格式见 `moshuo-stock-advisor/assets/config.example.json`），建议 `chmod 600`。

## 定时运行

技能只负责单次运行，每日触发交给宿主。以 cron 为例，每个交易日开盘前：

```
20 7 * * 1-5  cd ~/my-stock && <你的 Agent 非交互命令> "按 moshuo-stock-advisor 跑今天的持仓建议"
```

## 目录

```
moshuo-stock-advisor/   技能本体
  SKILL.md                单次运行流程与纪律
  references/rules.md     v2 规则：打分、信号优先级、成交与记账口径
  references/report-template.md  简报模板
  references/eastmoney-api.md    接口字段、腾讯备用线路、失败形态
  scripts/                daily / fetch_data / score / ledger / monitor / optimize / backtest / push / selftest
  assets/                 config、params、events、state 的模板
examples/sample-brief.md  一次正常运行产出的简报示例
docs/design-v1.md         v1 的设计取舍与被否掉的方案
docs/design-v2.md         v2 的改动、实测发现的硬伤、回测结果
docs/design-v3.md         v3 的数据依据：为什么默认不买、哪些维度被数据推翻、公告事件研究
```

## 声明

本项目是信息整理与规则化推演，**不构成投资建议**，规则在真实行情里可能亏损。是否下单由你决定。东方财富接口为免登录公开接口，无稳定性承诺。
