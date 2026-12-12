# P4a 两库隔离切换与恢复

2026 年 12 月 2 日，DSA 两个 SQLite 库在同一提交边界取得一致副本。隔离 PostgreSQL 完成六批迁移，受控中断后重跑成功。停写后按主键导出增量，从原备份恢复两个 SQLite 库。三次通过实际 DSA 路由核对业务数据，并分别检查切换后新增的汇率、监测轮次和分钟行情。[任务](../archive/tasks/2026-12-01-dsa-postgresql-storage.md) · [规格](../specs/2026-12-01-dsa-postgresql-storage.md#切换恢复与既有归档)

## 冻结时点与中断位置

北京时间 04:28:49，在运行中的开发 DSA 上以 `mode=ro` 分别开启两个 SQLite 读事务，实际读取以固定读视图。独立连接在固定两库前后核对第一库的 `data_version` 未变，因此第二个视图建立时也是两个副本共同的读点。随后在仍持有事务时分别在线备份，两个副本的完整性检查均通过。演练期间冻结副本没有应用写入者。[取样入口](../../scripts/local-runtime/freeze-dsa-sqlite.py)

| 冻结库 | 文件字节 | SHA-256 |
| --- | ---: | --- |
| stock_analysis.db | 44,916,736 | `6c9d6496e223b198ebaa29ed65c294b1f77b13cad709eabee1c5af6ffc87d94c` |
| rule-source-monitor.sqlite | 950,272 | `1b5477518d6c969b4caaddc8bdcd6ab8272bc15c17dd3959fe77cd298409ed58` |

从该副本向隔离库 `dsa_fixture` 导入。来源批先提交；子进程随后写完策略批四表并在同一事务内完成逐字段对账，在提交前以退出码 73 中断。独立连接确认已提交的来源批与原快照一致，策略四表均为 0 行。用原快照重新执行来源、策略、目录、汇率、监测运行和资料六批，22 张迁入表全部通过独立复核。[逐批迁移](../../scripts/local-runtime/migrate-provider-postgres.py)

## 六项业务回读

隔离应用挂载实际 DSA 的 FastAPI 路由并使用 Bearer 认证。按顺序装配冻结副本的只读仓储、PostgreSQL 仓储、恢复目录的 SQLite 业务仓储。定时线程及实源网络采集未启动。表中结果在三次读取间一致。[隔离应用与对账入口](../../scripts/local-runtime/verify-storage-cutover.py)

| 业务 | 实际入口（相对 /api/v1/thesis-ledger） | 相同结果 |
| --- | --- | --- |
| 分钟行情 | `POST /market/chart-bars`，带 `screeningAsOf` | 腾讯控股 11 月 30 日 5 分钟未复权 66 根，逐根量价、收线、可见时刻一致，末根 16:00 收盘 359.2。 |
| 路由 | `GET /control/policies/effective` | 生效修订 203，完整生效投影一致。比较时除去查询当时生成的展示时刻。 |
| 权限 | `GET /control/routes/capabilities` | 完整路由目录中 36 条持久账号权限逐项一致。另从原凭据核对富途 4 项、TickFlow 16 项、Tushare 16 项及 47 项已验证资格。 |
| 汇率 | `GET /market/fx-rates` | 原 2026-10-16 USD/CNY 为 6.676799774169922，来源 yfinance。 |
| 目录 | `GET /catalog/snapshot` | 原游标 `generation:50` 返回 60,954 条成员，完整有序成员内容摘要一致。 |
| 监测 | `GET /control/rule-monitor/checks/{id}` | 原运行 `00a890b8-6a6e-4acc-9911-0796e188945c` 为部分成功，7 份资料、2 项不可用，起止时刻及次数一致。 |

## 停写、增量与回退

隔离应用写入并读回受控增量后退出，此后无业务写进程。隔离 PostgreSQL 在原匿名卷重启，恢复进程用一个可重复读的只读事务对 22 张迁入表计算主键差异。从冻结文件另建工作副本，重放增量并逐表核对停写点的行数和内容摘要。两库完整性及外键检查通过后，一次发布整个恢复目录。其余 32 张表沿用备份内容。[增量封存与离线恢复](../../scripts/local-runtime/sqlite_cutover_delta.py)

| 增量 | 切换后写入和回退后的读数 |
| --- | --- |
| 主库汇率 | 新 ID 2，2026-12-02 USD/CNY 为 7.125，来源 `p4a-controlled`。原日期仍读到 ID 1 的旧价。 |
| 监测运行与触发记录 | `986969ea-31e0-4823-b7bd-57e0eb21d3a2` 手动入队、领取并以 `p4a_controlled_failure` 结算。恢复后按原 ID 读回相同状态、尝试次数、来源及起止时刻，历史总数 19 → 20。 |
| 分钟专库新增事实 | 切换后重放 G1 中国移动实源回执，新增 12 月 1 日的 36 根 5 分钟未复权收线；原始回执随恢复包保留。控制与监测库回退后，分钟接口继续从 PostgreSQL 取回 36 根。末根 13:30 收盘 78.3，首次可见 13:30:17.207687（香港时间）。 |

本次 SQLite 增量包 SHA-256 为 `47225270fd0282e54e004aa05ceeb4460d90c30d57178813e94817c19c936604`。隔离 PostgreSQL 回收后，再仅凭两份冻结文件、增量包及该摘要离线恢复一次，退出 0。传入错误摘要时退出 1，未发布恢复目录。开发 SQLite 最后核对仍为 1 条汇率、19 个监测运行，两项受控标记均为 0。分钟新增记录的市场时刻来自已有实源回执，本轮用回执重放模拟切换后的采集到达。

## 执行入口与私有留存

在 DSA 仓库执行只读取样，通过开发 DSA 容器读取 `/app/data`，tar 流写到私有目录，再将两库及 manifest 放入演练目录的 `base/`。宿主文件只对本机用户可读。基础快照含开发来源密文，本次恢复材料保留在 DSA 已由 Git 忽略的 `var/acceptance/p4a-20261202-final/`，其中 `changes.json` 为增量，`restored/` 为恢复后两库，另有两份分钟原件及运行标识。

```sh
umask 077
docker exec -i thesis-ledger-dev-dsa-1 python -B - /app/data \
  < scripts/local-runtime/freeze-dsa-sqlite.py > "$private_dir/source.tar"
```

在 `thesis-ledger-infra` 执行以下正式隔离入口，目标为专用临时容器的 `dsa_fixture`。使用随机本机端口，同卷重启后换进程复读。入口退出 0，隔离主库样本仍为 42，容器及匿名卷已回收。[隔离编排](../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs)

```sh
python=../daily-stock-analysis/.venv/bin/python
runner=../daily-stock-analysis/scripts/local-runtime/verify-storage-cutover.py
work=../daily-stock-analysis/var/acceptance/p4a-20261202-final
node scripts/isolated-dsa-postgres.mjs -- "$python" -B "$runner" cutover "$work" \
  --reprepare "$python" -B "$runner" recover "$work"
```

独立离线恢复在 DSA 仓库运行，输出为新的目录。再次进行整轮演练时，使用含冻结基线的新工作目录。

```sh
work=var/acceptance/p4a-20261202-final
.venv/bin/python -B scripts/local-runtime/sqlite_cutover_delta.py \
  "$work/base" "$work/changes.json" "$new_directory" \
  --sha256 47225270fd0282e54e004aa05ceeb4460d90c30d57178813e94817c19c936604
```

此外，权限、资格验证、汇率、分钟图表与监测历史七组定向回归共 85 项通过。

## 54 张表的行数与内容摘要

按 DSA 保全算法保留列序及 SQLite 类型，对每行计算 SHA-256，将排序后的行摘要序列再次取 SHA-256。停写列的“同左”表示行数和内容摘要均与冻结时相同。停写值与从增量包还原后的两库已逐表独立核对。[保全算法](../../scripts/local-runtime/dsa-state-retention.py)

### stock_analysis.db

| 表 | 冻结行数 | 冻结摘要 | 停写／回退行数及摘要 |
| --- | ---: | --- | --- |
| `agent_provider_turns` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `alert_cooldowns` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `alert_notifications` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `alert_rules` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `alert_triggers` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `analysis_history` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `backtest_results` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `backtest_summaries` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `conversation_messages` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `conversation_session_states` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `conversation_summaries` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `decision_signal_feedback` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `decision_signal_outcomes` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `decision_signals` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `fundamental_snapshot` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `intelligence_items` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `intelligence_sources` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `llm_usage` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `news_intel` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `portfolio_accounts` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `portfolio_cash_ledger` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `portfolio_corporate_actions` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `portfolio_daily_snapshots` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `portfolio_fx_rates` | 1 | `88f3ccfdbf9a6cf363349c48feeef68ef7801fbd9ddeb9233e1eafc3793dc14f` | 2，`fb3b9a64f2e63dfc1b4bf8f05d3eb9864c50470019a2864a530d40b74ef8e621` |
| `portfolio_position_lots` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `portfolio_positions` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `portfolio_trades` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `schema_migrations` | 1 | `db42a9a304018d00f2837e8910f6d6c69c91173e53ad916c4cccd90dabccb550` | 同左 |
| `screening_runs` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `skill_opinion_outcomes` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `skill_opinion_samples` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `stock_daily` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `thesis_ledger_account_access` | 4 | `f306d3a1f99051f2cb5fa546a14b466e57c52e6007c56679004bb5683ed8d977` | 同左 |
| `thesis_ledger_capability_verification` | 48 | `5e3563629d0d475bad0f00e2d965a034348c42df7e1e0cbabeeeb28b16cbc600` | 同左 |
| `thesis_ledger_catalog_ack` | 1 | `f5bd46888c1e5f39a63d3e774a8c0a42016c85ec2cb392dc0ff670c5a759b83c` | 同左 |
| `thesis_ledger_catalog_generation` | 5 | `38ec62f3199e4bc5718dfdd2462332f6a55867608a9a7f62192a2c6be7b3e298` | 同左 |
| `thesis_ledger_catalog_job` | 1670 | `bb9c454fbde3c299ee379902422477033cfbf4030def29ffbbfe266355f234ed` | 同左 |
| `thesis_ledger_policy_history` | 202 | `b3c277b33bcf60d75e023c7d055bfae8149bce044cbe93ca7dda821129991a22` | 同左 |
| `thesis_ledger_policy_state` | 1 | `4f7dfeeff9e34acb192b9cc7985cf9b30307831e4e123797d494411cc74460c1` | 同左 |
| `thesis_ledger_provider_config` | 11 | `b0ffff8c37b1f229cc9ee1f006b7b3c670fcbc7db64fbdf2280b4e3d8b4568a4` | 同左 |
| `thesis_ledger_provider_health` | 136 | `e963dcaa2d28d6aff641c618879959c5bf7428e6cea831442c324299f5070096` | 同左 |
| `thesis_ledger_provider_oauth_session` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `thesis_ledger_provider_request_budget` | 4 | `2bad1040e628229897de30994d77c3e2a2a1c67062e17636544e0387122e32c5` | 同左 |
| `thesis_ledger_provider_tombstone` | 0 | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | 同左 |
| `thesis_ledger_route_admission_v3` | 12 | `623369a502ee3b3436ba41e481ecfc87733d3c7d4d518606964eb99e4f7b7462` | 同左 |

### rule-source-monitor.sqlite

| 表 | 冻结行数 | 冻结摘要 | 停写／回退行数及摘要 |
| --- | ---: | --- | --- |
| `config` | 1 | `812388186527f8674e1fef45c2923782250c6d6ef020ce53d5b6dc4773ee71af` | 同左 |
| `latest` | 44 | `ce8d2e1a3c0c979d592a2a550d16ffe17faf4c1fee93e619bc362ad43abbf6b5` | 同左 |
| `rule_material_coverage_v1` | 2 | `9707a9199c0dbb9f54a7909cc92bf161e74557e0aac92a0505e56edfb4e9aa47` | 同左 |
| `run_failures` | 21 | `c2d447d2a3d8c18ac1993dd8eecf44128d22dc88638acc9a02383e8d0ffadf7a` | 同左 |
| `run_metadata` | 17 | `cf0ea1c60544d317a181c467e086ef05122565c0e7741f9d21cea8463629e21f` | 18，`a31a06b64ee0fbee121359f75c238530c45c99f78d746e094787334dcb85014d` |
| `runs` | 19 | `fe58c7289d7e8eaa9f85fb16f4a559ea137aef566de158f0da46b235b2772219` | 20，`0a7da0bd776911317fb85eae0bb98c80e712fcf1e5f201ab2357af51c4410342` |
| `schedule` | 1 | `8866ba71f5268167daa87a667be283f46157c02fa42cccb71d1fff043f962ac4` | 同左 |
| `version_snapshots` | 48 | `22d1df0fedb0e250d28f4e8777661778393497d06cb240b106448893558e1207` | 同左 |
| `versions` | 48 | `2e1fe08f64d168dfd94a600fa933fe9f512266c68dc7a2af3ac0ec5a8286e873` | 同左 |
