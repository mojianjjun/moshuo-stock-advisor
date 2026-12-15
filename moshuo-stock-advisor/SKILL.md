---
name: moshuo-stock-advisor
description: A 股单只股票的每日情报与持仓建议（长线仓 + 短线仓两套规则）。当用户提到某只 A 股的持仓建议、加仓/减仓/清仓、短线买卖点、止损止盈、仓位打分、股价情报简报、涨跌预测回测、模拟或真实持仓台账时使用；也用于把这类流程配置成每日定时任务。做的是：脚本采集东方财富（备用腾讯）硬数据并算出机械维度得分，筛出真正影响股价的消息，长线仓按五维分定拿多少、短线仓按六维分定今天动不动，按真实开盘价回填成交并与买入持有基准对比，产出简报并推送飞书/钉钉。
---

# moshuo-stock-advisor

管理**一只 A 股**的两套持仓规则，每次运行做好一天的事。每日定时触发交给宿主的调度器，本技能只负责单次运行。规则版本 v2，全文见 [rules.md](references/rules.md)。

## 不可违背的纪律

- 先硬数据、再消息、后打分；不编造价格、资金、新闻；缺数据标「待补/缺失」并降置信度，不估算。
- **能算的分数交给脚本，模型只打需要读懂内容的维度**。脚本给出的分数不得改写；模型维度的每个分数都要有一句带数字或事实的依据。
- 建议供用户参考，是否下单由用户决定；亏损、跑输基准必须如实写。
- 真实成本只用于展示浮盈亏，**不参与任何规则判断**；规则只用规则成本（最近一次成交价）。
- 不手改 `portfolio.json` 与 `predictions.csv`，一律通过 `ledger.py`。攒够 20 个交易日的实测结果才评估规则；中途不改规则，要改就升版本。

## 工作目录约定

在一个专属目录里运行（下称 `<dir>`），脚本默认读写当前目录：

| 文件 | 作用 | 谁维护 |
|---|---|---|
| `portfolio.json` | 两仓状态：股数、现金、挂单、净值、规则版本。唯一事实来源 | `ledger.py` |
| `predictions.csv` | 短线预测与复盘台账 | `ledger.py predict / review` |
| `worksheet.md` | 今日工作表：脚本已算好的分数、关键价位、留给模型的维度 | `daily.py` |
| `data/YYYY-MM-DD.json` | 当日硬数据 | `fetch_data.py` |
| `events.csv` | 催化剂日历 | 你（核验、追加） |
| `state.md` | 存量变量与关键口径（销量、业绩、资本运作、风险） | 你（更新） |
| `valuation.json` | 估值分位缓存 `{date, source, pb_pct}` | 你（每周刷新） |
| `YYYY-MM-DD.md` | 当日简报 | 你 |
| `config.json` | 飞书/钉钉凭据（600 权限） | 用户，不要打印 |

## 首次使用

把 `assets/` 下的模板拷到 `<dir>`，然后：

```bash
S=<技能目录>/scripts
python3 $S/ledger.py init --name <名称> --code <代码> --secid <市场.代码> \
  --long-shares N --short-shares N --cost <真实成本> --cash <现金> \
  --long-cap N --short-cap N --long-ref <P> --short-ref <P> \
  --base-date <规则启用日> --base-close <前一日收盘价>
```

`--long-ref/--short-ref` 是规则成本起算价（有持仓时必填），通常取规则启用前一交易日的收盘价。`--secid` 深市 `0.代码`、沪市 `1.代码`。

## 单次运行流程

**1 一键取数、复盘、算分**（应在开盘前运行）：

```bash
python3 $S/daily.py --dir <dir> [--peers 0.002594,1.601127,1.600104]
```

它会依次完成：取硬数据（本机 IP 被东方财富封禁时，把一台出口不同的主机写进 `<dir>/.fetch_via`，格式 `user@host`，请求即经它发出；东方财富失败自动切腾讯；同一当天 30 分钟内重复运行直接复用，不要删缓存强行重取——东方财富对短时多次请求会封 IP）→ 若在盘中运行自动丢掉当日未走完的 K 线 → 用上一交易日的真实开高低回填成交与净值、回填预测命中 → 把机械维度得分、S1/S2/R1/R2、日均振幅 A 写进 `<dir>/worksheet.md`。输出里的「复盘结果」直接抄进简报第四章。退出码 1 表示有数据项缺失，看工作表顶部的「问题项」。

**2 读工作表，补模型维度。** 工作表已给出估值、中期趋势、资金面、技术面、市场面的分数，以及「模型维度平均需要多少分才越过 ±0.5 阈值」。你只需打：长线的基本面趋势、催化与风险（可对估值/资金做 ±0.5 的同业与股东行为修正）；短线的消息面、情绪面、短期基本面（把隔夜外盘叠加到市场面）。缺数据的维度标「待补」并按 0 计。

**3 筛消息。** 搜最近 24~72 小时与该股直接相关的信息，按 [rules.md](references/rules.md) 的「股价影响过滤器」三问过滤，保留 4~8 条；没有就写「今日无重大影响信息」，不硬凑。核验 `events.csv` 每条状态。

**4 合成分数、出信号。** 按权重合成 L 与 S，写打分表；按 rules.md 得出长线目标股数与短线信号。短线仓分两次进出：信号当天动一半，下一交易日信号仍在再动另一半。

**5 登记，不改状态文件。**

```bash
python3 $S/ledger.py plan --book long|short --side buy|sell --shares N [--price P] [--append]   # 挂单；第一批用开盘市价单，后续批次用限价单并 --append
python3 $S/ledger.py predict --date <今天> --direction 上涨|震荡|下跌 --p-up N --p-flat N --p-down N \
  --S x --lo x --hi x --s1 x --s2 x --r1 x --r2 x --A x --L x --target N --long-advice .. --short-advice .. [--note ..]
python3 $S/ledger.py status    # 取战绩、规则成本、止损止盈线
```

挂单只在登记后的下一个交易日开盘撮合，所以 T+1 自动满足。`plan` 会拒绝超过持仓的卖出和超过上限的买入。

**6 写简报并推送。** 结构见 [report-template.md](references/report-template.md)，八章固定顺序，操作卡在最前。

```bash
python3 $S/push.py YYYY-MM-DD --dir <dir> --config config.json --dry-run   # 确认章节数与切块
python3 $S/push.py YYYY-MM-DD --dir <dir> --config config.json             # 正式发送
```

脚本按「## 章节」切块、全量不删内容；某渠道失败写明原因，不中断。之后更新 `state.md`、`events.csv`、`valuation.json`（`valuation.json` 超过 5 天或今天是周一才重新搜索 PB 分位并注明来源）。

**7 评估。** `ledger.py status` 的 `predictions.verified` 满 20 后：净值对比买入持有、短线仓累计盈亏、命中率对比「无脑报震荡」。跑输或为负 → 标「当前版本未达标」并给改进方向，不要直接改规则。

## 改规则前后

改阈值、权重、信号前先跑粗检，看仅凭价格信号时规则会不会在震荡里被来回打脸：

```bash
python3 $S/backtest.py --secid <secid> --bars 250
```

它只含价格类维度，不是对完整规则的证明。改任何脚本后跑 `python3 $S/selftest.py`（不联网），全部通过再提交。

接口字段、数据源切换与失败形态见 [eastmoney-api.md](references/eastmoney-api.md)。
