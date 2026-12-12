# P2d 历史汇率与主 SQLite 库逐表处置

2026 年 12 月 2 日，从运行中的开发 DSA 以只读连接和 SQLite 在线备份取得一致副本。快照为 44,916,736 字节，完整性检查通过。45 张用户表均在规格清单内。使用同一快照在临时 PostgreSQL 结构 v7 导入四批共 13 张现用表，逐表核对行数和全部列。开发环境验收后仍从 SQLite 读回原汇率。[迁移任务](../tasks/2026-12-01-dsa-postgresql-storage.md)

## 按历史日期读取及新增 ID

源快照仅有 ID 1。查询 2026-10-15 时两个方向均无记录。查询 2026-10-16 时，正向 USD → CNY 为 6.676799774169922，反向 CNY → USD 为 0.1497723510997936。两种仓储通过同一汇率服务返回相同的报价、日期、来源和时效状态。原行为 yfinance、is_stale 为 0，更新时间为 2026-10-17 05:36:13.752391，无时区。迁后按原 ID 核对了全部列。

在 2026-10-17 增加同币对的受控报价，写入前该日期读到 ID 1，写入后读到 ID 2、7.25。对同币对同日期再写 7.5，仍为 ID 2。隔离 PostgreSQL 同卷重启并重复准备结构，新进程从 10 月 17 日读回 ID 2、7.5、来源 p2d-controlled 和时效标志，反向为 1/7.5；按 10 月 16 日仍读回 ID 1 和原价。显式导入旧 ID 后，迁移程序在同一事务内按历史最大 ID 向前校准自增序列。[汇率仓储](../../../src/data/fx_rate_postgres.py) · [业务复读](../../../scripts/local-runtime/verify-fx-postgres.py)

## 45 张源表的处置

下表列出快照的主键、实际行数和处置。非空表的 SHA-256 沿用 DSA 保全程序的逐行类型编码、行摘要排序及汇总算法。空表共用空行集合摘要 `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945`。汇率另以币对和日期为业务唯一键。

| 源表 | 原主键 | 行数 | 处置 | 非空表内容摘要 |
| --- | --- | ---: | --- | --- |
| `thesis_ledger_account_access` | provider_id | 4 | P2a 迁入 | `f306d3a1f99051f2cb5fa546a14b466e57c52e6007c56679004bb5683ed8d977` |
| `thesis_ledger_capability_verification` | route_id | 48 | P2a 迁入 | `5e3563629d0d475bad0f00e2d965a034348c42df7e1e0cbabeeeb28b16cbc600` |
| `thesis_ledger_provider_config` | provider_id | 11 | P2a 迁入 | `b0ffff8c37b1f229cc9ee1f006b7b3c670fcbc7db64fbdf2280b4e3d8b4568a4` |
| `thesis_ledger_provider_oauth_session` | session_id | 0 | P2a 迁入 | — |
| `thesis_ledger_provider_tombstone` | provider_id | 0 | P2a 迁入 | — |
| `thesis_ledger_policy_history` | consumer, revision | 202 | P2b 迁入 | `b3c277b33bcf60d75e023c7d055bfae8149bce044cbe93ca7dda821129991a22` |
| `thesis_ledger_policy_state` | consumer | 1 | P2b 迁入 | `4f7dfeeff9e34acb192b9cc7985cf9b30307831e4e123797d494411cc74460c1` |
| `thesis_ledger_provider_health` | scope_key | 136 | P2b 迁入 | `e963dcaa2d28d6aff641c618879959c5bf7428e6cea831442c324299f5070096` |
| `thesis_ledger_route_admission_v3` | consumer, route_key_json, provider_id, upstream_source | 12 | P2b 迁入 | `623369a502ee3b3436ba41e481ecfc87733d3c7d4d518606964eb99e4f7b7462` |
| `thesis_ledger_catalog_ack` | consumer | 1 | P2c 迁入 | `f5bd46888c1e5f39a63d3e774a8c0a42016c85ec2cb392dc0ff670c5a759b83c` |
| `thesis_ledger_catalog_generation` | generation | 5 | P2c 迁入 | `38ec62f3199e4bc5718dfdd2462332f6a55867608a9a7f62192a2c6be7b3e298` |
| `thesis_ledger_catalog_job` | id | 1670 | P2c 迁入 | `bb9c454fbde3c299ee379902422477033cfbf4030def29ffbbfe266355f234ed` |
| `portfolio_fx_rates` | id | 1 | P2d 迁入 | `88f3ccfdbf9a6cf363349c48feeef68ef7801fbd9ddeb9233e1eafc3793dc14f` |
| `schema_migrations` | version | 1 | 备份留存 | `db42a9a304018d00f2837e8910f6d6c69c91173e53ad916c4cccd90dabccb550` |
| `thesis_ledger_provider_request_budget` | request_key | 4 | 备份留存 | `2bad1040e628229897de30994d77c3e2a2a1c67062e17636544e0387122e32c5` |
| `agent_provider_turns` | id | 0 | 空表跳过 | — |
| `alert_cooldowns` | id | 0 | 空表跳过 | — |
| `alert_notifications` | id | 0 | 空表跳过 | — |
| `alert_rules` | id | 0 | 空表跳过 | — |
| `alert_triggers` | id | 0 | 空表跳过 | — |
| `analysis_history` | id | 0 | 空表跳过 | — |
| `backtest_results` | id | 0 | 空表跳过 | — |
| `backtest_summaries` | id | 0 | 空表跳过 | — |
| `conversation_messages` | id | 0 | 空表跳过 | — |
| `conversation_session_states` | session_id | 0 | 空表跳过 | — |
| `conversation_summaries` | id | 0 | 空表跳过 | — |
| `decision_signal_feedback` | id | 0 | 空表跳过 | — |
| `decision_signal_outcomes` | id | 0 | 空表跳过 | — |
| `decision_signals` | id | 0 | 空表跳过 | — |
| `fundamental_snapshot` | id | 0 | 空表跳过 | — |
| `intelligence_items` | id | 0 | 空表跳过 | — |
| `intelligence_sources` | id | 0 | 空表跳过 | — |
| `llm_usage` | id | 0 | 空表跳过 | — |
| `news_intel` | id | 0 | 空表跳过 | — |
| `portfolio_accounts` | id | 0 | 空表跳过 | — |
| `portfolio_cash_ledger` | id | 0 | 空表跳过 | — |
| `portfolio_corporate_actions` | id | 0 | 空表跳过 | — |
| `portfolio_daily_snapshots` | id | 0 | 空表跳过 | — |
| `portfolio_position_lots` | id | 0 | 空表跳过 | — |
| `portfolio_positions` | id | 0 | 空表跳过 | — |
| `portfolio_trades` | id | 0 | 空表跳过 | — |
| `screening_runs` | id | 0 | 空表跳过 | — |
| `skill_opinion_outcomes` | id | 0 | 空表跳过 | — |
| `skill_opinion_samples` | id | 0 | 空表跳过 | — |
| `stock_daily` | id | 0 | 空表跳过 | — |

旧迁移登记 1 行和旧请求预算 4 行留存在本机 DSA 的 `var/acceptance/dsa-postgresql-p2d/20261202/retained.sqlite`。该文件以 0600 权限创建，SHA-256 为 `2924fd5633a420e9fb4aefaecf14cc56b770d89167dd811d7fc53962a8a49adc`。重开归档后，列结构和逐行内容均与快照一致。隔离目标中有全部 13 张迁入表，未创建备份留存表及 30 张退役表。

另在独立受控 SQLite 库中按原结构写入 stock_daily 历史记录，ID 73。盘点结果为「历史留存」1 行，重复验收及独立打开归档均读回原 ID、代码、日期和收盘价。该样本单独验证非空分支；上表行数全部取自真实只读快照。[逐表核对与归档程序](../../../scripts/local-runtime/audit-stock-sqlite.py)

## 执行入口与结果

从 DSA 仓执行逐表盘点，参数为冻结快照和私有归档路径。从 infra 仓运行已有隔离编排，依次导入 provider、policy、catalog、fx 四批，再重复导入汇率以验证幂等性。数据库重启后独立复读，命令退出 0，隔离主库样本值仍为 42，临时容器与卷均由入口回收。以下变量分别指向同一冻结快照、私有归档及临时受控 ID 回执。

```bash
# 在 daily-stock-analysis/
.venv/bin/python -B scripts/local-runtime/audit-stock-sqlite.py "$snapshot" "$retained_archive"

# 在 thesis-ledger-infra/
dsa_python=../daily-stock-analysis/.venv/bin/python
verify=../daily-stock-analysis/scripts/local-runtime/verify-fx-postgres.py
node scripts/isolated-dsa-postgres.mjs -- \
  "$dsa_python" -B "$verify" prepare "$snapshot" "$id_receipt" --reprepare \
  "$dsa_python" -B "$verify" verify "$snapshot" "$id_receipt"
```

19 项汇率仓储、缓存时刻与 HTTP 定向回归通过。另在 v7 隔离专库复读 D1 的 66 根行情，末根 EMA20 为 358.792843192。最后从运行中的开发 DSA 只读复查，汇率表仍只有原 ID 1，受控来源为 0 行。正式停写快照、部署切换与恢复归 P4。
