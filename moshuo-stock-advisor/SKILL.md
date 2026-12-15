---
name: moshuo-stock-advisor
description: A 股单只股票的每日情报与持仓建议（长线仓 + 短线仓两套规则）。当用户提到某只 A 股的持仓建议、加仓/减仓/清仓、短线买卖点、止损止盈、仓位打分、股价情报简报、涨跌预测回测、模拟或真实持仓台账时使用；也用于把这类流程配置成每日定时任务。做的是：脚本采集东方财富硬数据（盘口/日K/周K/主力资金/融资融券/大宗/大盘同业），筛出真正影响股价的消息，长线仓按五维分定拿多少、短线仓按六维分定今天动不动，按真实开盘价回填成交并与买入持有基准对比，产出简报并推送飞书/钉钉。
---

# moshuo-stock-advisor

管理**一只 A 股**的两套持仓规则，每次运行做好一天的事：复盘昨日 → 采硬数据 → 筛消息 → 长线仓定股数 → 短线仓定信号 → 简报 → 台账 → 推送。每日定时触发交给宿主的调度器，本技能只负责单次运行。

## 不可违背的纪律

- 先硬数据、再消息、后打分；不编造价格、资金、新闻；缺数据就标「缺失」并降置信度，不估算。
- 建议供用户参考，是否下单由用户决定；亏损、跑输基准必须如实写。
- 真实成本只用于展示浮盈亏，**不参与任何规则判断**；规则只用规则成本（最近一次成交价）。
- 规则有版本号。攒够 20 个交易日的实测结果才评估；中途不改规则，要改就升版本。
- 成交只在次日复盘时按真实行情回填；当天只登记挂单。凭据放 `config.json`，不进简报、不进输出。

## 工作目录约定

在一个专属目录里运行（例：`changan/`），相对路径均基于它：

| 文件 | 作用 | 谁维护 |
|---|---|---|
| `portfolio.json` | 两仓状态：股数、现金、挂单、净值、规则版本。唯一事实来源 | `ledger.py` |
| `predictions.csv` | 短线预测与复盘台账 | 你（追加/覆盖当日行） |
| `events.csv` | 催化剂日历 | 你（核验、追加） |
| `state.md` | 存量变量与关键口径（销量、业绩、资本运作、风险） | 你（更新） |
| `valuation.json` | 估值分位缓存 | 你（每周刷新） |
| `data/YYYY-MM-DD.json` | 当日硬数据 | `fetch_data.py` |
| `YYYY-MM-DD.md` | 当日简报 | 你 |
| `config.json` | 飞书/钉钉凭据（600 权限） | 用户，不要打印 |

首次使用：把 `assets/` 下的模板拷到工作目录，再执行
`python3 scripts/ledger.py init --state portfolio.json --name <名称> --code <代码> --secid <市场.代码> --long-shares N --short-shares N --cost X --cash Y --long-cap N --short-cap N --long-ref P --short-ref P --base-date D --base-close C`
（`--long-ref/--short-ref` 是规则成本起算价，通常取规则启用前一交易日收盘价）。

## 单次运行流程

**0 复盘。** 判断是否交易日（非交易日只做第 0、4 步的复盘与展望）。运行
`python3 scripts/fetch_data.py --secid <secid> --peers <同业secid> --dir .`。
取上一交易日的开/高/低/收，执行
`python3 scripts/ledger.py review --date <上一交易日> --open O --high H --low L --close C`，
把输出的成交、未成交挂单、净值写进简报「昨日复盘」。回填 `predictions.csv` 最近一条待验证记录：实际涨跌幅、方向命中（|实际| < 0.6A 记震荡）、幅度命中（实际落在预测区间内）。`review` 对同一日期只生效一次。

**1 读数据。** 从 `data/` 的 JSON 读盘口、日K指标（MA5/10/20/60、量比、连阳连阴、20 日高低点、日均振幅 A、60 日位置）、周K指标、主力资金、融资融券、大宗、大盘同业。`problems` 非空时：缺的那项按 0 分并在依据里写明、置信度降一级；盘口快照缺失且兜底（搜索该股行情）也失败 → 两仓一律「不动」。隔夜外盘用搜索获取。估值分位以 PB 为主，`valuation.json` 超过 5 天或今天是周一才重新搜索并注明来源与日期。

**2 筛消息。** 搜最近 24~72 小时与该股直接相关的信息，按 [rules.md](references/rules.md) 的「股价影响过滤器」三问过滤，保留 4~8 条；没有就写「今日无重大影响信息」，不硬凑。核验 `events.csv` 每条状态。

**3 长线仓。** 按 rules.md 五维打分得 L，映射目标股数，核对逻辑破坏清单。需要调仓时登记挂单：
`python3 scripts/ledger.py plan --book long --side buy|sell --shares N [--price P] [--append]`（第一批用开盘市价单，后续批次用限价单并 `--append`）。

**4 短线仓。** 按 rules.md 六维打分得 S，给方向、三态概率、区间、S1/S2/R1/R2，按信号优先级得出持有/卖出/买回/清仓；同样用 `plan --book short` 登记。T+1：今天买的最早明天卖。

**5 写简报。** 结构见 [report-template.md](references/report-template.md)，八章固定顺序，操作卡在最前。

**6 台账。** `predictions.csv` 追加当日一行（表头见模板）；`state.md`、`events.csv`、`valuation.json` 有变化就更新。

**7 推送。** `python3 scripts/push.py YYYY-MM-DD --dir . --config config.json --dry-run` 确认章节数与切块，再去掉 `--dry-run` 正式发送。脚本按「## 章节」切块、全量不删内容；某渠道失败写明原因，不中断。

**8 评估。** `predictions.csv` 满 20 行带实际值后：比较净值与买入持有基准、短线仓累计盈亏、方向命中率与「无脑报震荡」基准。跑输或为负 → 标「当前版本未达标」并给改进方向，不要直接改规则。

接口字段、失败形态与兜底顺序见 [eastmoney-api.md](references/eastmoney-api.md)。
