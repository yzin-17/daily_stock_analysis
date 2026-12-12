# DSA 文档中心

本仓维护 ThesisLedger 的独立数据服务。文档分类见[文档指南](DOCUMENTATION-GUIDE.md)，运行入口见[项目说明](../README.md)。

## 当前查阅入口

| 内容 | 入口 |
| --- | --- |
| 数据服务的范围与保全合同 | [纯数据服务规格](specs/2026-10-18-data-only-service.md) |
| 数据接口、来源能力及适配边界 | [长期设计](design/README.md) |
| 需求范围与验收 | [产品规格](specs/README.md) |
| 凭据、NAV 生产及账户权限 | [运维指南](guides/README.md) |
| 验证记录与固定样本 | [验证证据](evidence/README.md) |
| 股票目录维护 | [Tushare 股票列表指南](guides/TUSHARE_STOCK_LIST_GUIDE.md) |
| 贡献与许可证归属 | [贡献指南](guides/CONTRIBUTING.md)、[英文版](guides/CONTRIBUTING_EN.md)、[公开来源借鉴说明](guides/2026-11-04-astock-public-source-attribution.md) |
| 版本变化 | [CHANGELOG](CHANGELOG.md) |
| DSA 专库与双库切换 | [现行规格](specs/2026-12-01-dsa-postgresql-storage.md) · [最终复核](archive/reviews/2026-12-02-dsa-postgresql-storage.md) · [归档任务](archive/tasks/2026-12-01-dsa-postgresql-storage.md) |
| 已完成任务与原产品资料 | [归档](archive/README.md) |

## 文档边界

`design/` 保存长期接口与适配设计，`specs/` 保存需求与验收合同，`guides/` 保存使用、开发和维护说明，`evidence/` 保存验证材料，`archive/` 保存已完成或被替代资料。新任务和独立审查按实际需要建立目录。

原分析产品、LLM、Bot、告警、WebUI 和桌面客户端的资料位于 [archive/legacy/](archive/legacy/README.md)，保留原语言、历史命令和关联素材。当前服务的研究、模型、账户与客户端消费由[ThesisLedger](../../thesis-ledger/docs/README.md)维护，部署编排由[infra](../../thesis-ledger-infra/docs/README.md)维护。

## 当前任务

2026 年 12 月 12 日核对，本仓没有未结任务。[来源推荐与盘中采样](archive/tasks/2026-11-10-provider-recommendation-and-intraday-probe.md)、[竞技场公开网页搜索](archive/tasks/2026-11-12-research-public-search.md)已归档。自选盘中报价和走势的真实验收由[主仓任务索引](../../thesis-ledger/docs/tasks/README.md)列出的两份任务承接。

## 历史验收与现行合同

港股小名单已完成盘中验证。A 股即时试筛保留完整分母，现有账号和路由下全市场五分钟后台跟踪不开放，见[主仓分钟行情与额度任务](../../thesis-ledger/docs/archive/tasks/2026-12-01-screening-minute-data.md)。

新闻准入工具残留清理已完成，见[归档任务](archive/tasks/2026-11-14-news-admission-cleanup.md)；当前入口与显式选源要求见[本地运行工具](guides/local-runtime-tools.md)。

基础行情缓存生产者、前置门禁合同收敛及腾讯日线响应窗口修复已完成，见[归档入口](archive/README.md)。现行控制与来源合同仍由specs维护；该结案不认证其他失败来源已恢复。

常规竞技场按需历史资料和本地收费日期范围外按需刷新已验收，见[历史资料归档](archive/tasks/2026-11-12-arena-history.md)与[收费刷新归档](archive/tasks/2026-11-12-local-rule-demand-refresh.md)。

复权日线非对称能力核实与适配已完成，见[归档任务](archive/tasks/2026-11-11-adjusted-daily-capability-audit.md)及[上游与窗口证据](evidence/2026-11-11-adjusted-daily-capability-audit.md)。

Yahoo 日线价格缺失排查与修复已完成，见[归档任务](archive/tasks/2026-11-11-yahoo-daily-price-missing.md)及[真实窗口证据](evidence/2026-11-11-yahoo-daily-price-missing.md)。历史数据按需读取的本仓实现与主仓最终验收已对账，记录已[归档](archive/tasks/2026-10-09-history-data-on-demand.md)。纯数据服务和腾讯周期窗口任务亦已完成，见[归档入口](archive/README.md)。

当前合同继续从 [specs/](specs/) 和[架构说明](design/README.md)查阅。`evidence/` 中被跨任务、主仓或 CI 引用的记录保留稳定位置，不作为另一套当前任务状态。

Tushare 补查已结束，研究价格和基金估值的原验收记录见[主仓归档](../../thesis-ledger/docs/archive/README.md#2026-年-12-月-12-日任务核对)。
