# 行情接口：东方财富（主）与腾讯（备用）

全部为免登录公开接口，2026-12-15 实测可用；`scripts/fetch_data.py` 已封装（`--source auto|eastmoney|tencent`），通常不需要手工调用。字段含义与失败形态在此备查。

## 数据源切换

`auto` 模式下东方财富失败的项自动改用腾讯：盘口快照、日K、周K、大盘与同业四项可顶替；**主力资金、融资融券、大宗只有东方财富**，失败即记入 `problems`。输出 JSON 用 `snapshot_source / daily_source / weekly_source` 标明实际来源。

2026-12-15 实测：连续十几次请求后，东方财富 `push2`/`push2his` 对本机两条出口同时返回空回复（建连成功、无响应，`http 000`），持续超过 30 分钟；腾讯线路不受影响，且逐日 K 线与东方财富完全一致。所以每次运行只调一遍，不要在短时间内反复取数。

## 调用纪律

- `push2.eastmoney.com` 偶发返回空响应（http 000），属限流：每次调用间隔 3~5 秒，失败重试 ≤3 次。
- 价格、涨跌幅、换手率、振幅字段需 ÷100。
- `ulist.np/get` **不能带 `ut` 参数**，带了返回空。
- 主力资金用 `fflow/kline/get`；`fflow/daykline/get` 已失效（rc=100）。
- 兜底顺序：重试 → 搜索该股行情（如 Yahoo Finance 的 `<代码>.SZ`/`.SS`）→ 标「盘口数据缺失」并禁止调仓。
- 公开接口无稳定性承诺，失效时以「数据缺失」处理，不要换接口硬凑。

## 接口清单

前缀 `P = https://push2.eastmoney.com/api/qt`，`PH = https://push2his.eastmoney.com/api/qt`，`DC = https://datacenter-web.eastmoney.com/api/data/v1/get`。

| 用途 | URL（`{secid}` 如 `0.000625`，深市前缀 0、沪市 1） | 关键字段 |
|---|---|---|
| 盘口快照 | `{P}/stock/get?secid={secid}&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f116,f117,f162,f167,f168,f169,f170,f171,f86` | f43 最新价 f44 高 f45 低 f46 开 f47 成交量(手) f48 成交额 f60 昨收 f116 总市值 f117 流通市值 f162 PE(动) f167 PB f168 换手 f170 涨跌幅 f171 振幅 f86 时间戳 |
| 日K | `{PH}/stock/kline/get?secid={secid}&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61&klt=101&fqt=1&end=20500101&lmt=60` | 每根：日期,开,收,高,低,量(手),额,振幅%,涨跌幅%,涨跌额,换手% |
| 周K | 同上，`klt=102&lmt=120`（约 2.5 年） | 同上 |
| 主力资金 | `{P}/stock/fflow/kline/get?lmt=10&klt=101&secid={secid}&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56&ut=b2884a393a59ad64002292a3e90d46a5` | 每根：日期,主力净流入,超大单,大单,中单,小单（元） |
| 融资融券 | `{DC}?reportName=RPTA_WEB_RZRQ_GGMX&columns=ALL&source=WEB&sortColumns=DATE&sortTypes=-1&pageSize=10&pageNumber=1&filter=(scode%3D%22{代码}%22)` | RZYE 融资余额 RZJME 融资净买入 RZJME5D RQYL 融券余量 |
| 大宗交易 | `{DC}?reportName=RPT_DATA_BLOCKTRADE&columns=ALL&source=WEB&sortColumns=TRADE_DATE&sortTypes=-1&pageSize=10&pageNumber=1&filter=(SECURITY_CODE%3D%22{代码}%22)(TRADE_DATE%3E%3D%27{起始日}%27)` | PRICE VOLUME AMOUNT PREMIUM_RATIO；返回 `code=9201` 表示区间内无大宗 |
| 大盘与同业 | `{P}/ulist.np/get?fltt=2&secids=1.000001,0.399001,0.399006,{secid},{同业}&fields=f12,f14,f2,f3` | f12 代码 f14 名称 f2 价 f3 涨跌幅% |

## 腾讯备用线路

| 用途 | URL | 字段 |
|---|---|---|
| 日K / 周K（前复权） | `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=<sz000625>,day或week,,,<根数>,qfq` | `data.<代码>.qfqday` 每根：日期,开,收,高,低,量(手)。涨跌幅与振幅需自行按前收计算 |
| 批量快照 | `https://qt.gtimg.cn/q=sz000625,sh000001,...`（GBK） | 按 `~` 分隔的位置：3 现价 4 昨收 5 开 6 量(手) 30 时间 32 涨跌幅% 33 高 34 低 38 换手% 44 流通市值(亿) 45 总市值(亿) 46 PB 52 PE(动) |

腾讯快照取的是实时值：开盘前等于上一交易日收盘；盘中则是当日实时，不能当「昨日收盘」用。

## 时点注意

- 盘前调用时，盘口快照与日K/周K最后一根都是**上一交易日**的数据，可直接作复盘与基准。
- 盘中调用时，日K最后一根是当日未走完的 K 线：均线、量比会被污染。盘中使用需丢掉最后一根。
- 融资融券数据为 T+1 早晨更新，盘前最新一条通常是前一交易日的。
