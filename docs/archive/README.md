# 历史文档归档

已完成实施记录保留原任务 ID、证据和失败边界；现行合同继续留在 `specs/`。当前执行从[任务索引](../README.md)进入。

## 已完成任务

- [竞技场公开网页搜索](tasks/2026-11-12-research-public-search.md)。三市场 Tavily 实际搜索与开关检查通过。
- [来源推荐与盘中采样](tasks/2026-11-10-provider-recommendation-and-intraday-probe.md)。D1～D6 已交付，原时点偏差与来源覆盖见[精确推荐与盘中采样](../../../thesis-ledger/docs/archive/tasks/2026-11-10-routing-recommendation-and-intraday-probe.md)。

- [美股当前报价执行资料](tasks/2026-11-14-us-live-execution-evidence.md)。DSA 来源验收完成，原比赛于 12 月 12 日结束。

- [常规竞技场按需历史资料](tasks/2026-11-12-arena-history.md)。两证券、22 个证券日通过开发环境读回。

- [本地收费规则按需刷新](tasks/2026-11-12-local-rule-demand-refresh.md)。R01 至 R05 完成，正式更新后读回上交所公共费用。

- [2026-12-02 DSA PostgreSQL 存储迁移](tasks/2026-12-01-dsa-postgresql-storage.md)。两库 54 张表已对账，开发环境已切换。[最终一致性复核](reviews/2026-12-02-dsa-postgresql-storage.md)

- [2026-11-28 后台报价来源执行](tasks/2026-11-06-background-quote-source.md)。富途和 HiThink 快照已接入并完成本批验收，现行合同见[后台报价规格](../specs/2026-11-06-background-quote-source.md)。

- 2026-11-27 行情来源兼容与 Tushare 错误分类已完成目标验收及远端门禁。TickPlus 调查结案，准入结论为不接入。[行情读取与来源校验任务](tasks/2026-11-27-upstream-market-reader-followups.md) · [Tushare 回包校验任务](tasks/2026-11-27-tushare-endpoint-resilience.md)

- [2026-11-14 新闻准入工具残留清理](tasks/2026-11-14-news-admission-cleanup.md)：通用入口、显式选源与消费者已收敛，验证结果见任务链接。

- [精确K线缓存控制上下文](tasks/2026-11-12-bar-cache-context.md)、[前置门禁合同收敛](tasks/2026-11-12-cache-prerequisite-gate-reconciliation.md)及[腾讯日线响应窗口修复](tasks/2026-11-11-tencent-daily-response-window.md)：完整门禁、正式生产者与目标消费分别验收；共享证据继续保留稳定位置。

- 复权日线非对称能力核实：[规格](specs/2026-11-11-adjusted-daily-capability-audit.md)、[任务](tasks/2026-11-11-adjusted-daily-capability-audit.md)、[上游与窗口证据](../evidence/2026-11-11-adjusted-daily-capability-audit.md)。

- 沪深 ETF 来源与富途接入：[规格](specs/2026-11-11-futu-cn-etf-daily.md)、[任务](tasks/2026-11-11-futu-cn-etf-daily.md)、[真实窗口证据](../evidence/2026-11-11-futu-cn-etf-daily.md)。

- Yahoo 日线价格缺失：[规格](specs/2026-11-11-yahoo-daily-price-missing.md)、[任务](tasks/2026-11-11-yahoo-daily-price-missing.md)、[真实窗口证据](../evidence/2026-11-11-yahoo-daily-price-missing.md)。

- [腾讯周期窗口实施与验收](tasks/2026-10-05-tencent-period-window.md)
- [股票历史状态按需读取实施记录](tasks/2026-10-09-history-data-on-demand.md)
- [DSA 纯数据服务实施任务](tasks/2026-10-18-data-only-service.md)
- [基金披露日期证据 DSA 实施任务](tasks/2026-10-21-fund-disclosure-date-evidence.md)
- [市场资料事实合同与执行任务](tasks/2026-11-03-market-reference-data.md)
- [衍生品与可转债适配任务](tasks/2026-11-04-derivative-reference-data.md)
- [分钟派生周期指标任务](tasks/2026-11-04-minute-provided-points.md)
- [公开来源市场资料适配任务](tasks/2026-11-04-public-reference-data.md)
- [首批备用来源语义核对任务](tasks/2026-11-04-reference-backup-qualification.md)
- [ETF公共收费来源任务](tasks/2026-11-05-etf-public-fee-sources.md)
- [MiniRacer原生运行时串行化任务](tasks/2026-11-05-miniracer-runtime-serialization.md)
- [官方收费来源监测任务](tasks/2026-11-05-rule-source-monitoring.md)

## 原产品资料

[原产品历史区](legacy/README.md)保存源码退役后的指南、LLM、Bot、客户端、旧 API 规格和素材。共享验证资料继续留在 [evidence/](../evidence/)，不重复复制。

本轮核对见[三仓整理记录](../../../thesis-ledger/docs/archive/reviews/2026-11-05-three-repository-documentation.md)。
