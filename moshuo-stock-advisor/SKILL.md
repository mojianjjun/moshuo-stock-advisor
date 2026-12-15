---
name: moshuo-stock-advisor
description: A 股单只股票的每日情报与持仓建议（长线仓 + 短线仓两套规则，v3：短线默认不买，只在事件驱动或超卖且盈亏比达标时才推买入），并常驻监控重大公告与股价异动。当用户提到某只 A 股的持仓建议、加仓/减仓/清仓、短线买卖点、止损止盈、仓位打分、股价情报简报、涨跌预测回测、模拟或真实持仓台账、重大消息提醒、盘中异动提醒时使用；也用于把这类流程配置成每日或每 10 天的定时任务。做的是：脚本采集东方财富（备用腾讯）硬数据并算出机械维度得分，筛出真正影响股价的消息，长线仓按四维分定拿多少、短线仓按五维分定今天动不动，按真实开盘价回填成交并与买入持有基准对比，产出简报并推送飞书/钉钉；monitor.py 轮询巨潮公告与实时报价，命中才推送；optimize.py 每 10 天按数据复核参数。
---

# moshuo-stock-advisor

管理**一只 A 股**的两套持仓规则，每次运行做好一天的事。每日定时触发交给宿主的调度器，本技能只负责单次运行。规则版本 v3，全文见 [rules.md](references/rules.md)，为什么这样定见仓库 `docs/design-v3.md`。

三件独立的事：**每日简报**（下面第 1~6 步）、**及时通知**（`monitor.py` 常驻）、**参数复核**（`optimize.py` 每 10 天）。

## 不可违背的纪律

- 先硬数据、再消息、后打分；不编造价格、资金、新闻；缺数据标「待补/缺失」并降置信度，不估算。
- **短线默认不买**。无脑买入的胜率只有约 44% 且扣费后为负；只在 rules.md「买入资格」成立且盈亏比 ≥ 2 时才推「买」，其余日子明确写「不买」。不要为了给出建议而放宽这条。
- **能算的分数交给脚本，模型只打需要读懂内容的维度**。技术面、中期趋势只作参考不计分，也不要偷偷把它们加回来。脚本给出的分数不得改写；模型维度的每个分数都要有一句带数字或事实的依据。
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
| `params.json` | 阈值与权重（超卖阈值、止损止盈、盈亏比、权重、提醒阈值）；缺省用 `assets/params.example.json` | `optimize.py` |
| `event_stats.json` | 公告类别的历史表现（近两年） | `optimize.py` |
| `monitor_state.json` / `monitor.log` | 监控的已见公告、当日已触发提醒、心跳 | `monitor.py` |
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

它会依次完成：取硬数据（本机 IP 被东方财富封禁时，把一台出口不同的主机写进 `<dir>/.fetch_via`，格式 `user@host`，请求即经它发出；东方财富失败自动切腾讯；同一当天 30 分钟内重复运行直接复用，不要删缓存强行重取——东方财富对短时多次请求会封 IP）→ 若在盘中运行自动丢掉当日未走完的 K 线 → 用上一交易日的真实开高低回填成交与净值、回填预测命中 → 把机械维度得分、S1/S2/R1/R2、日均振幅 A、**买入资格与盈亏比检查**写进 `<dir>/worksheet.md`。输出里的「复盘结果」直接抄进简报第四章。退出码 1 表示有数据项缺失，看工作表顶部的「问题项」。

**2 读工作表，补模型维度。** 工作表已给出估值、资金面的分数（中期趋势、技术面只作参考），以及「模型维度平均需要多少分才越过 ±0.5 阈值」。你只需打：长线的基本面趋势、催化与风险（可对估值/资金做 ±0.5 的同业与股东行为修正）；短线的消息面、情绪面、短期基本面（把隔夜外盘叠加到市场面）。缺数据的维度标「待补」并按 0 计。

**先查 `monitor_state.json` 里今天是否已有公告推送**，再到巨潮核对昨日盘后至今的公告：业绩、产销类且判定为未消化实质利好 → 事件驱动资格成立；回购、增持、重组、引战、减持类只写进简报，不作买入理由。

**3 筛消息。** 搜最近 24~72 小时与该股直接相关的信息，按 [rules.md](references/rules.md) 的「股价影响过滤器」三问过滤，保留 4~8 条；没有就写「今日无重大影响信息」，不硬凑。核验 `events.csv` 每条状态。

**4 合成分数、出信号。** 按权重合成 L 与 S，写打分表；按 rules.md 得出长线目标股数与短线信号。**买入**必须同时满足：工作表里「买入资格」成立（事件驱动或超卖），且「盈亏比检查」通过（≥ `params.json` 的 `reward_risk_min`）；不满足就写「不买」，并说明卡在哪一条。卖出、止盈、清仓照 rules.md 执行。短线仓分两次进出：信号当天动一半，下一交易日信号仍在再动另一半。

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

## 及时通知（monitor.py）

```bash
python3 $S/monitor.py --dir <dir> --once --test     # 先单轮验证并发一条「监控已启动」
```

然后让它常驻（systemd 服务、supervisor 或 `nohup`），不依赖模型、不消耗模型额度。它轮询巨潮公告（交易时段 4 分钟、其余 10 分钟）与腾讯实时报价（交易时段每分钟），命中才推送：

- 新公告按标题分三级：【重大】业绩/产销/增减持/回购/重组/停牌/问询/处罚 → 立即推送并附该类公告的历史表现；【普通】→ 推送；【静默】制度、章程、议事规则 → 不推。
- 价格较昨收涨/跌超过 `alert.price_pct` 推一次，超过 `price_pct_major` 再推一次，每档每方向每天最多一条。
- 短线仓有持仓且价格 ≤ 规则成本 × (1 − `stop_pct`%) → 当天推送一次。

简报第一章加一行「盘中监控：运行中 / 心跳时间」，读 `monitor_state.json` 的 `heartbeat`；心跳超过 10 分钟要提醒用户。推送只报事实，不替用户判断买不买。

## 参数复核（optimize.py，每 10 天）

```bash
python3 $S/optimize.py --dir <dir> --push
```

产出 `<dir>/optimize-report.md`：实测战绩、公告事件研究更新、超卖/止损/止盈参数的滚动回测。它只改 `params.json` 里的数值，且必须同时满足守卫条件（检验窗 ≥ 60% 不差于当前、合计收益更高、交易 ≥ 8 次）才会采纳并升小版本号。报告说「维持当前参数」时不要自行调整阈值。把结论写进当日简报的「战绩」段。

## 改规则前后

改阈值、权重、信号前先跑粗检，看仅凭价格信号时规则会不会在震荡里被来回打脸：

```bash
python3 $S/backtest.py --secid <secid> --bars 250
```

它只含价格类维度，不是对完整规则的证明。改任何脚本后跑 `python3 $S/selftest.py`（不联网），全部通过再提交。

接口字段、数据源切换与失败形态见 [eastmoney-api.md](references/eastmoney-api.md)。
