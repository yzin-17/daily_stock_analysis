# P4b 开发环境双库切换回执

2026 年 12 月 2 日，开发环境 DSA 已使用应用角色连接 `thesis_ledger_dsa`，结构版本为 9。两个旧 SQLite 库已停写。原有 42 条分钟行情和主仓 Server 的历史筛选运行均可读回。本文时间使用北京时间。[任务](../archive/tasks/2026-12-01-dsa-postgresql-storage.md) · [迁移规格](../specs/2026-12-01-dsa-postgresql-storage.md)

## 停写备份与逐表对账

两次均在 `thesis-ledger-infra` 执行 `DSA_STORAGE_OPERATION=apply ./scripts/update.sh dsa`。入口持有部署锁，核实 DSA 是数据卷唯一的运行容器，停止 DSA，并在挂载该卷的写入者清零后启动一次性维护容器。第二次执行退出 0，专库原有分钟表继续保留。DSA 运行镜像为 `sha256:77ee109275b1c5612a0a5275f3bffe031c04a1c52cfa132c44de2692e0cd08f0`。[正式入口](../../../thesis-ledger-infra/scripts/runtime/update.mjs) · [应用迁移与恢复](../../scripts/local-runtime/storage-cutover.py)

第二次停写点为 **04:54:30**，迁移 ID 为 `b1efbc6d60b94d1b958d3d4059d7420f`。两个副本均通过 SQLite 完整性检查。六批业务表在同一 PostgreSQL 事务内逐字段比对，通过后又按原 SQLite 类型规范化并核对每张表的行数、内容摘要。首次失败的备份单独保留。

| 停写文件 | SHA-256 |
| --- | --- |
| stock_analysis.db | `487428a25343389ababb3fe3f89335db1c07e2111e32f9415b891c0eab2f046a` |
| rule-source-monitor.sqlite | `2f9e79c7110180571467ebad9f525bfa61e2eff883aeae55898019262bf3eda5` |

| 处置 | 表数 | 停写点行数 |
| --- | ---: | ---: |
| 迁入专库，逐表行数与摘要一致 | 22 | 2,292 |
| 原库备份留存，包含旧结构版本和请求预算记录 | 2 | 5 |
| 退役空表，在停写点重新查数 | 30 | 0 |

主库迁入 13 表，监测库迁入 9 表。OAuth 会话表随主库迁入，停写时有 0 条会话。导入保留原凭据密文、修订号、运行 ID 和历史错误。完整表名、源端行数与摘要、已迁表的目标行数与摘要可逐项核对。[54 项逐表清单](2026-12-02-dsa-postgresql-storage-p4b-tables.json)

私有备份位于 DSA 数据卷 `/app/data/storage-migrations/b1efbc6d60b94d1b958d3d4059d7420f/base/`。另从卷只读导出一份宿主备份 `daily-stock-analysis/var/acceptance/p4b-20261202/final-stop.tar`，重新核对包内两个文件的摘要。归档大小为 45,926,400 字节，SHA-256 为 `aa420de15442040f64fa65c1556c29f5b96f6107b7804a47ff29e395adee7318`。

## 重启后的业务入口

实际 DSA HTTP 接口和 Server 读回结果与切换前的基线一致。业务回执位于 `thesis-ledger-infra/.maintenance-backups/dsa-storage/apply-LUlzaT/{before,after}.json`。比较包括完整分钟窗口和筛选运行的摘要。[业务核对程序](../../scripts/local-runtime/verify-storage-live.py)

| 业务 | 实际入口与读回结果 |
| --- | --- |
| 分钟行情 | `/market/chart-bars` 按 12 月 2 日零点的可见性读取富途未复权 5 分钟行情。腾讯控股、中国移动各 21 根，均为已收线。12 月 1 日末根均在 16:00 收线，收盘价分别为 350.0、78.5 港元，首次可见时刻分别为 22:16:57.946834、22:16:59.423043。两次全窗口摘要一致。 |
| 路由 | `/control/policies/effective` 读回生效修订 203，去除响应生成时间后完整策略摘要一致。 |
| 权限 | `/control/routes/capabilities` 返回完整目录，36 项引用持久化权限报告，其权限内容摘要一致。 |
| 汇率 | `/market/fx-rates` 读回 2026 年 10 月 16 日 USD/CNY 汇率 6.676799774169922，来源为 yfinance。 |
| 证券目录 | `/catalog/snapshot` 返回游标 `generation:50`、60,954 项，全量成员摘要一致。 |
| 监测 | `/control/rule-monitor/checks/00a890b8-6a6e-4acc-9911-0796e188945c` 保留原状态 `partial`，尝试 1 次，涉及 7 份资料，其中 2 份不可用。 |

Server 通过 `GET /api/v1/screening-runs/{id}` 分别读回以下两轮。完整响应摘要覆盖版本身份、冻结成员、判断与收线记录。[原 G1 回执](../../../thesis-ledger/docs/evidence/2026-12-01-strategy-editor-screening-g1.md)

| 原运行 ID | 版本 | 应扫 | 已判断 | 待更新 | 命中 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `47e52b3b-3c90-4cc8-af92-ae5a3a845c5d` | 1 | 2 | 2 | 0 | 1 |
| `4734da21-54e2-4f9d-9d26-ceb6da63e823` | 1 | 2 | 2 | 0 | 2 |

## 切换后的新增写入

完成业务读回后再次与停写备份逐表核对。此时 54 项的新增、修改和删除均为零。随后由 DSA 实际监测入口提交单一来源 `official-rules/cn-stock-auction-fees` 的检查，运行 ID 为 `900a3871-710d-46db-925a-b48edeca01b8`。接口和专库先后读回同一条排队记录，旧 SQLite 按该 ID 查得 0 行。

04:54:44 按 ID 从实际接口读回终态 `partial`，尝试 1 次。7 份资料中有 2 份记录 `document_http_error`，与原轮的错误种类和数量一致。专库直接查询确认该运行和两条失败记录，历史接口总数从 19 增至 20。每个标的的分钟窗口仍有 21 根。

## 首次失败与恢复

首次执行退出 1。04:49:22 的停写备份已完成对账，新 DSA 启动时因控制存储类继承顺序冲突退出。正式入口自动停写、保全 PostgreSQL 增量，并按 P4a 路径从首次备份恢复两个 SQLite 库。增量包覆盖 54 项，业务行新增、修改、删除均为零，SHA-256 为 `f4238acf543aeedb9d26306144afa4e7b244f48e05cdca53587dd3eb5b35cbfb`。恢复后实际业务读回与首次切换前完全一致。该轮独立宿主备份为 `daily-stock-analysis/var/acceptance/p4b-20261202/first-stop-and-rollback.tar`，业务比较位于 `thesis-ledger-infra/.maintenance-backups/dsa-storage/apply-Bh9Ykp/`。[P4a 带增量回退演练](2026-12-02-dsa-postgresql-storage-p4a.md)

修正继承顺序后，隔离专库通过真实应用生命周期启动、六类业务读回和恢复，镜像构建也检查控制存储类可以加载。正式切换期间，以重启后的实际接口读回及首笔验收写入前的零差异核实写入边界。随后给部署入口补入服务开放前的只读候选检查，并在已切换镜像以 PostgreSQL 只读事务复核同一业务基线。该候选检查在本轮正式切换后独立验证。两仓相关测试通过，含 DSA 118 项业务测试、16 项载荷与快更测试、infra 11 项部署测试。[切换编排](../../../thesis-ledger-infra/scripts/runtime/dsa-storage-switch.mjs)

维护容器启动时出现一次长桥 SDK 目录的写权限探测提示。独立检查确认正式 DSA 进程用户对该目录具备写权限。本轮权限验收覆盖已存报告的读回，未发起新 OAuth 授权。
