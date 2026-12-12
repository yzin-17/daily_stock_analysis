# DSA 的 PostgreSQL 存储迁移

首次制定于 2026-12-01。复用现有 PostgreSQL 实例，给 DSA 分配独立数据库和应用角色。在专库就绪后，港股小名单验证与控制数据的隔离副本迁移可并行。两个 SQLite 库的开发环境切换仍须先通过各批对账和恢复演练。[归档任务](../archive/tasks/2026-12-01-dsa-postgresql-storage.md) · [最终一致性复核](../archive/reviews/2026-12-02-dsa-postgresql-storage.md) · [主仓分钟行情与额度规格](../../../thesis-ledger/docs/specs/2026-12-01-screening-minute-data.md) · [原数据服务保全合同](2026-10-18-data-only-service.md)

## 归属与第一份数据

ThesisLedger 主库保存策略、跟踪、轮次和判断，Server、Worker 经 DSA 的行情接口消费数据。DSA 负责新库的结构版本、应用连接、读写、业务迁移和恢复校验。infra 通过已有部署入口提供数据库、角色、连接与备份编排。应用角色的写权限限于 DSA 专库，主仓 Prisma 迁移继续管理 ThesisLedger 自己的结构。现用 DSA 的 `DATABASE_PATH` 指向 `stock_analysis.db`，收费规则来源监测另有独立文件。沿用两库完成了纯数据服务拆分时的保全。新任务按下表逐项交接。[当前编排](../../../thesis-ledger-infra/compose.yml) · [DSA 原存储约定](2026-10-18-data-only-service.md#43-存储与任务保留)

首份数据为腾讯控股 `00700.HK` 的 `futu/futu` 原生 5 分钟未复权窗口。按市场和交易所、证券和类型、周期、价格口径、实际来源及区间收线识别行情。保存本地交易日、开高低收、成交量额、来源时间标签、完成状态、实际首次可见时刻与可追溯的输入修订。重复观察同一内容可复用原事实。若内容更正，保留新内容实际可见时刻以及先前判断可读的版本。另一个进程按判断时刻读取时应得到当时可见的窗口。[D1 首选回执](../../../thesis-ledger/docs/evidence/2026-11-30-strategy-editor-screening-d1.md#两次独立实读)

## 主 SQLite 库的逐表迁移清单

2026-12-01 开发库 `stock_analysis.db` 有 45 张用户表。以下清单按当前业务代码、当日只读盘点及旧服务的逐表留存记录整理。实施时对停写快照逐表复核，记录表名、行数、业务键与内容摘要。持久化凭据保留密文、密钥版本及解密所依赖的现有配置，报告只记验证结果。[历史逐表清单](../evidence/2026-10-20-dg2b-retention.json) · [控制存储](../../src/services/thesis_ledger_control.py)

| 来源表 | 当前读写入口 | 目标处理与核对 |
| --- | --- | --- |
| `thesis_ledger_policy_state` | `apply_policy_v3`、`effective_policy_v3` | 迁当前策略、修订、启停、路由及生效状态。 |
| `thesis_ledger_policy_history` | `apply_policy_v3` 追加、[路由缓存代次](../../src/services/thesis_ledger_cache_route_epoch.py)读取历史 | 按消费者和修订逐条迁，核对旧修订与当前指向。 |
| `thesis_ledger_route_admission_v3` | `record_route_admission_v3`、`get_route_admission_v3` 及撤销入口 | 保留精确来源、资格范围、状态、证据、版本与有效期。 |
| `thesis_ledger_provider_config` | `save_provider_config`、`provider_credential_snapshot` 及 OAuth 成功回调 | 搬迁启停、配置、凭据密文、版本。同事务完成会话与凭据更新。 |
| `thesis_ledger_provider_tombstone` | `remove_provider`、`provider_registry` 及 OAuth 提交前检查 | 建立现用结构，按实有行迁移移除标记，保留对迟到回调的约束。 |
| `thesis_ledger_provider_health` | `record_health`、`health`、`provider_registry` | 迁按来源与能力记录的健康、熔断状态及原检查时刻。 |
| `thesis_ledger_provider_request_budget` | 控制库初始化建表，`claim_provider_request_budget` 已直接放行 | 当日 4 行旧记录仅随迁移备份逐行留存核对。富途双额度从 OpenD 和实际调用记账。 |
| `thesis_ledger_catalog_generation` | 目录生成、`catalog_snapshot`、`catalog_delta` | 迁代次、成员、校验值及游标，按代次回读完整快照。 |
| `thesis_ledger_catalog_job` | `trigger_catalog_job`、`recover_catalog_jobs`、`get_catalog_job` | 迁原任务 ID、状态、租约、代次和失败原因。按既有规则恢复。 |
| `thesis_ledger_catalog_ack` | `catalog_ack` 接收消费者确认 | 迁每个消费者的确认代次、校验值、游标和时间。 |
| `thesis_ledger_capability_verification` | [资格发布与回读](../../src/services/thesis_ledger_capability_verification.py) | 迁逐路由验证记录及本表的 `@identity-key`，按原凭据与适配修订复读。 |
| `thesis_ledger_account_access` | [保存和匹配权限报告](../../src/services/thesis_ledger_account_access_store.py)、[路由目录](../../src/services/thesis_ledger_route_catalog.py) | 3 份报告与本表的 `@identity-key` 一起迁。当前配置离线读回富途 4 项、TickFlow 16 项、Tushare 16 项，核对共 36 项的状态。 |
| `thesis_ledger_provider_oauth_session` | [长桥授权会话](../../src/services/provider_oauth_store.py)的创建、回调、取消及恢复 | 目标建表，按停写时实有会话迁。盘点时为 0 行。受控样本验证成功会话的密文读回，以及重启后未完成会话按 `OAUTH_RESTARTED` 结束。 |
| `portfolio_fx_rates` | [汇率仓储](../../src/data/fx_rate_repository.py)的查询与更新 | 保留行 ID、币对、日期、来源、精度与更新时间，核对直接与反向读取以及迁后新增 ID。 |
| `schema_migrations` | 旧产品迁移登记，现库 1 行 | 原登记随备份留存，DSA 专库单独登记自己的结构版本。 |

**30 张退役业务表。** 当日开发库逐表为 0 行，运行容器的业务代码没有按这些表名读取或写入。目标结构跳过下表所列各项。若其他环境出现历史行，按该环境留存历史内容并单独对账，再完成切换。[原产品退役范围](2026-10-18-data-only-service.md) · [旧业务表留存回执](../evidence/2026-10-20-dg2b-retention.md)

| 旧功能 | 表名 |
| --- | --- |
| 对话、分析与用量 | `agent_provider_turns`、`conversation_messages`、`conversation_session_states`、`conversation_summaries`、`analysis_history`、`llm_usage` |
| 告警 | `alert_rules`、`alert_triggers`、`alert_notifications`、`alert_cooldowns` |
| 决策、选股及回测 | `decision_signals`、`decision_signal_feedback`、`decision_signal_outcomes`、`screening_runs`、`backtest_results`、`backtest_summaries`、`skill_opinion_samples`、`skill_opinion_outcomes` |
| 资讯与旧行情 | `intelligence_sources`、`intelligence_items`、`news_intel`、`fundamental_snapshot`、`stock_daily` |
| 原生组合 | `portfolio_accounts`、`portfolio_cash_ledger`、`portfolio_corporate_actions`、`portfolio_daily_snapshots`、`portfolio_position_lots`、`portfolio_positions`、`portfolio_trades` |

## 规则来源监测库的逐表迁移清单

`rule-source-monitor.sqlite` 保存收费规则资料监测。配置、运行、文档版本和覆盖推进分别对账。关联关系沿用运行 ID、资料身份与内容摘要。[监测事务](../../src/services/rule_monitor_store.py) · [观察写入](../../src/services/rule_monitor_observations.py) · [监测历史](../../src/services/rule_monitor_history.py)

| 来源表 | 当前读写入口 | 目标处理与核对 |
| --- | --- | --- |
| `config` | `RuleMonitorStore.config/configure` | 保留选源、开关及配置修订。 |
| `schedule` | `set_schedule`、`schedule_due` | 保留 cron、业务时区和下一次到期时刻。 |
| `runs` | `enqueue/claim/finish`、历史读取 | 保留原运行 ID、状态、占有者、租约、尝试次数及计数，按原轮次恢复。 |
| `run_metadata` | 手动或定时入队、历史读取 | 按运行 ID 保留触发方式。 |
| `run_failures` | 观察写入、历史读取 | 保留原运行、资料身份与失败原因。 |
| `versions` | 观察写入、`RuleMonitorVersions.read` | 保留内容摘要、资料集及初次和末次观察时间。 |
| `latest` | 观察写入、状态查询 | 保留每份资料的当前版本、最后检查及变更状态。 |
| `version_snapshots` | 观察写入、[版本读取与比较](../../src/services/rule_monitor_versions.py) | 按原摘要回读完整正文、格式、采集时间或不可用原因，保留正文中的 U+0000 字符。[P3b 正文与差异回执](../evidence/2026-12-02-dsa-postgresql-storage-p3b.md) |
| `rule_material_coverage_v1` | [覆盖读取、占用与发布](../../src/services/local_rule_coverage_store.py) | 保留覆盖区间、状态和依据，恢复后同一资料缺口只处理一次。 |

监测配置与运行五表迁入专库的 `rule_monitor`。按源时区和到期时刻推进调度，定时入队与更新下一次到期时刻在同一事务中完成。重启后按排队的原 ID 领取。运行中的租约过期后，保留原 ID、尝试次数以及 `interrupted/lease_expired`。[P3a 隔离回执](../evidence/2026-12-02-dsa-postgresql-storage-p3a.md)

## 切换、恢复与既有归档

先在隔离副本验证迁移、重复执行和恢复。目标切换时识别并停下两个 SQLite 库的写入者，备份与停写点对齐。目标写入只在逐表对账与 DSA 业务回读通过后开放。切换后登记新增写入。回退前先停止新写入，保存并对账切换后的增量，再恢复相应业务读写。已在 DSA 专库采到的分钟事实也须能读回。[P4b 开发环境切换回执](../evidence/2026-12-02-dsa-postgresql-storage-p4b.md) · [P4a 两库回退及逐表摘要](../evidence/2026-12-02-dsa-postgresql-storage-p4a.md) · [原库留存校验](../../scripts/local-runtime/dsa-state-retention.py) · [数据库恢复入口](../../scripts/deployment/restore-sqlite.py) · [开发部署约定](../../../AGENTS.md#docker-操作入口强制约束)

主仓 PostgreSQL 另有四张审计归档。`MarketBarSeriesCoverageArchive` 与 `MarketBarSeriesFactArchive` 保存退役行情缓存的覆盖和事实。`DesiredProviderPolicyLegacyArchive` 与 `DesiredProviderPolicyRevisionLegacyArchive` 保存转换前的来源策略和修订。四表由主仓升级与审计管理，DSA 的迁入清单只包括前述两个 SQLite 库的现用数据。[主仓归档登记](../../../thesis-ledger/apps/server/prisma/raw-owned-tables.json)

## 验收标准

| 编号 | 可观察结果 |
| --- | --- |
| P-AC1 | 独立角色在 DSA 专库完成幂等写入。第二个进程按判断时刻读回 D1 的 66 根、末根收盘价 359.2 与原 EMA20，取得原收线与首次可见时刻。 |
| P-AC2 | 主 SQLite 库每张表有迁移或留存结果。当前策略、旧修订、目录、权限、凭据、OAuth 及汇率可通过原业务入口回读。受控新增写入可重开。 |
| P-AC3 | 9 张监测表的关联与内容可复查。重启后同一定时轮次只结算一次，版本快照、失败原因与覆盖证据可查。 |
| P-AC4 | 隔离演练与目标切换各有停写点、可恢复备份、逐表及业务对账、增量处理和恢复回执。原筛选归档及新采分钟行情可由相应业务入口回读。 |
