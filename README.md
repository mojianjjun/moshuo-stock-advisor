# moshuo-stock-advisor

A 股单只股票的每日情报与持仓建议技能：**长线仓**按五维分决定拿多少，**短线仓**按六维分决定今天动不动。给 Claude Code、DeepSeek Harness、Codex 等任何能执行 shell 的 Agent 用，也可以配成每日定时任务。

## 它解决什么

手工做持仓决策时常见三种亏法：被浮亏绑架舍不得动、被一两天的涨跌来回甩、凭感觉进出却从没验证过自己的方法。这个技能把决策拆成三件可检查的事：

- **该拿多少**：估值、基本面、中期趋势、资金、催化五个维度打分，中性就不动，只有明显偏多或偏空才分批调仓；另设四条「逻辑破坏」条件，触发即离场。
- **今天动不动**：短线分给出当日方向、区间、支撑压力，按固定优先级产出持有 / 卖出 / 止盈 / 买回 / 清仓信号，含止损止盈和 T+1。
- **方法到底行不行**：成交按次日真实开盘价回填，净值对比同期买入持有，记录最大回撤与短线累计盈亏。攒够 20 个交易日再评估，不许中途改规则。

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

之后对 Agent 说「按 moshuo-stock-advisor 跑今天的持仓建议」，它会依次完成：采集东方财富硬数据 → 复盘昨日成交 → 筛消息 → 两仓打分 → 写简报 → 更新台账 → 推送。

三个脚本也可以单独用：

| 脚本 | 作用 |
|---|---|
| `fetch_data.py` | 盘口、日K、周K、主力资金、融资融券、大宗、大盘同业，一次取齐并算好均线、量比、振幅等 |
| `ledger.py` | 两仓台账：初始化、登记挂单、按真实行情回填成交、净值与最大回撤 |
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
  references/rules.md     打分规则、信号优先级、成交与记账口径
  references/report-template.md  简报与台账模板
  references/eastmoney-api.md    接口字段、失败形态、兜底顺序
  scripts/                fetch_data.py / ledger.py / push.py
  assets/                 config、events、state 的模板
docs/design-v1.md         v1 规则的设计取舍与被否掉的方案
```

## 声明

本项目是信息整理与规则化推演，**不构成投资建议**，规则在真实行情里可能亏损。是否下单由你决定。东方财富接口为免登录公开接口，无稳定性承诺。
