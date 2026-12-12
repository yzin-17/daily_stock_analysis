# 精确推荐与盘中 K 线观察

## 推荐目录

`SourceDefinition.upstream_groups` 声明服务上游归属，`recommendation_priority` 可按精确绑定返回非负用途优先级和中文理由。数值越小越优先；没有明确依据时不声明。目录兼容增加可选 `credentialRequired`、`recommendation`，旧消费者升级前应核对严格解析契约。

`readEvidence:true` 只复用与当前适配修订、凭证代次、有效期和已验证读取范围相符的既有准入，不新增实测数据库。已配置凭证、接口权限成功或健康状态不能代替读取证据，也不把已验证标的和窗口扩展为全市场历史质量保证。

当前复用目录已经核验的事件准入快照，不为基础行情额外查询或要求人工准入。没有可比较证据的接口不获得质量加权；当前来源没有声明用途数值优先级时，继续使用同等条件待选择规则。

## 请求保护

AKShare、efinance 的随机间隔、Tushare 本地分钟计数、公共随机等待、台湾机构读取间隔、搜索批次间隔及 ETF 单标报价十分钟频次阻断已退出执行。旧内部方法和构造参数兼容保留，但不等待、不计数、不写频次记录；历史频次表与记录保留，不做结构升级。`fetch_tushare_stock_list.py` 的主动间隔也已移除。

SDK 自带保护、请求超时、失败重试退避、熔断、单标读取、资源并发锁和权限检查冷却继续保留。限频和额度错误不在同一目标上立即重复请求，备用仅沿当前路由选择。上游 HTTP 429、额度耗尽、401 和403分别保留限频、额度、认证及权限分类，不能把付费功能限制统一解释为额度不足。

## 只读采样入口

运行时使用 `ReadOnlyProbeStore`，SQLite 以只读模式打开并启用 `query_only`。下列目录预检不请求上游：

```bash
python -B -m src.services.thesis_ledger_intraday_observation --markets CN HK US --plan
```

实际时间编排由相邻 infra 的 `scripts/intraday-provider-observation.mjs` 负责。每批调用模块一次，第二批起通过 `--previous-stdin` 传入累计回执；最多四批、每来源每市场十二次逻辑查询，共享同一供应商多个服务上游的预算。每周期选择一个已就绪的具体绑定作为代表，不把未采接口认作通过。

采样直接消费来源精确绑定，适配器使用 `cache=False`，绕过应用结果缓存，读取前后核对凭证及本地资格。代表标的为沪深 `600519.SH`、香港 `00700.HK`、美国 `AAPL.US`，按各市场当地日期取1分钟、60分钟和日线。明确限频、额度或权限限制后停止该来源该市场的其余读取。逻辑查询可能包含 SDK 的身份核对或分页请求，十二次不是十二个 HTTP 包。

记录计划时间、每次实际起止时间、延迟、绑定修订及最后三根 K 线的 OHLCV。`adapterComplete` 与绑定暴露的原始 `sourceConfirmation` 分开；未暴露原始标识时明确记空，不能据此推断上游没有标识。同根数值变化、新 K 线出现和未变化分别报告，未变化不能证明来源只返回确认数据。

## 富途港股股票五分钟时间标签

富途历史接口的 `time_key` 使用市场时区。2026-11-30 的 `00700.HK` 不复权五分钟窗口共 66 根，早市标签从 09:35 到 12:00，午市从 13:05 到 16:00。结合港交所持续交易时段，富途港股股票的原生五分钟绑定使用 `interval-end`。适配器保留来源标签，在观察时钟达到该标签时判定此柱已收线，实际采集时间保存在 `observedAt`。[富途历史 K 线字段](https://openapi.futunn.com/futu-api-doc/quote/request-history-kline.html) · [港交所证券交易时段](https://www.hkex.com.hk/Services/Trading-hours-and-Severe-Weather-Arrangements/Trading-Hours/Securities-Market?sc_lang=zh-HK)

## 富途美股股票分钟时间标签

纽约 2026-11-30 的苹果股票常规交易时段为 09:30–16:00。富途未复权一分钟窗口共 390 根，标签从 09:31 至 16:00。五分钟窗口共 78 根，标签从 09:35 至 16:00。按每五根一分钟线合成后，全部五分钟线的开、高、低、收、量均与富途原生数据相等，时间标签等于组内最后一根。11 月 27 日为提前收市，42 根五分钟线从 09:35 至 13:00。相应美股股票绑定保留原标签，并按区间终点判定收线。来源的实际可见时刻另存于 `observedAt`。[全市场筛选验收](../../thesis-ledger/docs/evidence/2026-12-01-strategy-editor-screening-g2.md)

## 验收与缓存边界

中港与美股采样报告及原时点偏差见[精确推荐与盘中采样](../../thesis-ledger/docs/archive/tasks/2026-11-10-routing-recommendation-and-intraday-probe.md)。缓存策略另见[基础行情缓存归档](../../thesis-ledger/docs/archive/tasks/2026-11-11-market-base-result-cache.md)。

## 上交所主板开盘取证

`GET /api/v1/thesis-ledger/market/sse-stock-opening-observation` 接受一个主板 A 股代码及北京时间 09:30 的 `openAt`。在当日五分钟取证窗口内，按开盘截点判断完整停牌列表，再从已选且可用的东方财富报价目标核验同一标的的开盘价、来源时钟和精确涨跌停。响应保留有效政策修订和来源摘要，供开盘调仓赛冻结。

当前上交所 A 股竞价公共收费可经本地资料路由读取，适用 2026 年 11 月 27 日至 12 月 31 日。采用新版上交所收费指引及代收公告，原收费资料的独立窗口和历史可见性口径继续适用。
