# 行情接口：东方财富（主）与腾讯（备用）

全部为免登录公开接口，2026-12-15 实测可用；`scripts/fetch_data.py` 已封装（`--source auto|eastmoney|tencent`），通常不需要手工调用。字段含义与失败形态在此备查。

## 数据源切换

`auto` 模式下东方财富失败的项自动改用腾讯：盘口快照、日K、周K、大盘与同业四项可顶替；**主力资金、融资融券、大宗只有东方财富**。输出 JSON 用 `snapshot_source / daily_source / weekly_source` 标明实际来源。

**不要用新浪的资金流向替代东方财富主力资金**：2026-12-15 用三个交易日核对，其中两天方向相反（12-04 东财 +0.13 亿 / 新浪 -0.59 亿；12-03 东财 -0.50 亿 / 新浪 +0.14 亿），两边对“主力”的划分口径不同。主力资金缺失时就标缺失，`score.py` 会只用融资数据算资金面并写明。

## 东方财富封 IP：表现、原因、处理

2026-12-15 实测：

- **表现**：`push2.eastmoney.com`、`push2his.eastmoney.com` 及其编号子域名（`99.`、`21.`、`60.`）对本机建立连接后立刻断开、无任何响应（curl `http=000`，耗时 0.03~0.13 秒）；换 User-Agent、Referer、加 `ut` 参数、改用 http 都无效。同一 IP 访问 `datacenter-web.eastmoney.com`（融资融券、大宗）和行情网页正常。持续超过 75 分钟仍未解封。
- **原因（据证据推断）**：针对 IP 的封禁，只作用于行情 API 主机，与请求头无关。触发因素是短时间内的大量自动化请求：约 40 分钟内 30~50 次请求，且失败后每次重试 3 下；出口是云服务器 IP（腾讯云上海段），这类地址通常被从严计。
- **一个容易误判的地方**：本机代理对国内站点走直连，“经代理”和“直连”实际是同一个出口 IP。当时以为“两条线路都被封”，其实只有一个 IP。
- **无法确定的**：具体阈值、统计窗口、解封时长。只知道一天 4 次请求的日常用法连续几个月没有触发过。

脚本内置的处理：

1. 识别到“建连后 0.5 秒内被断开”即判定为封禁，**不再重试**，本次运行不再访问该主机。
2. 在 `<dir>/data/.em_cooldown` 写入解封时间（2 小时后）；冷却期内 `auto` 模式直接使用腾讯，不试探东方财富。
3. `daily.py` 默认复用 30 分钟内的当日数据（`--max-age-min`），同一天反复运行不会重复请求。
4. 回测用 `--source tencent`，不碰东方财富行情主机。

要彻底规避只能换出口 IP（家庭宽带、其它地区的服务器），或改用有授权的数据服务。技能内置的做法是 `--via`：

```bash
echo "root@<中转主机>" > <dir>/.fetch_via      # 或每次传 --via root@host[:port]
```

设置后所有东方财富请求改由该主机用 curl 发出（远端只需 ssh 免密与 curl，不需要 Python），本机不直连；有中转时不套用本机冷却期。中转主机连续失败 3 次会自动改回本机直连并在输出的 `via_dropped` 标明。2026-12-15 实测：中转出口为重庆电信宽带，东方财富七项全部取到，耗时 7 秒。`.fetch_via` 含内网地址，不要提交进仓库。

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

## 公告源（巨潮资讯）

| 用途 | 调用 | 说明 |
|---|---|---|
| 解析 orgId | `GET https://www.cninfo.com.cn/new/data/szse_stock.json` | 返回全部股票的 `code → orgId`；orgId 不能由代码推出（000625 → gssz0000625），缓存到 `<dir>/cninfo_org.json` |
| 最新公告 | `POST https://www.cninfo.com.cn/new/hisAnnouncement/query`，表单 `pageNum=1&pageSize=15&column=szse&tabName=fulltext&stock=<代码>,<orgId>&isHLtitle=true` | 带 `User-Agent` 与 `Referer: https://www.cninfo.com.cn/`；GET 同一地址返回 500。`announcementTime` 多为当日 0 点，只有日期没有时刻，所以「新公告」靠 `announcementId` 去重。历史查询加 `seDate=YYYY-MM-DD~YYYY-MM-DD`，每页 30 条 |
| 公告原文 | `http://static.cninfo.com.cn/<adjunctUrl>` | PDF |

2026-12-15 实测：长安近两年 390 条公告可完整拉取；`monitor.py` 交易时段 4 分钟一轮、其余 10 分钟一轮。

## 时点注意

- 盘前调用时，盘口快照与日K/周K最后一根都是**上一交易日**的数据，可直接作复盘与基准。
- 盘中调用时，日K最后一根是当日未走完的 K 线：均线、量比会被污染。盘中使用需丢掉最后一根。
- 融资融券数据为 T+1 早晨更新，盘前最新一条通常是前一交易日的。
