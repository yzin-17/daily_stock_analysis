# DSA 存储迁移最终一致性复核

2026 年 12 月 2 日，P-AC1–P-AC4 全部通过。开发环境 DSA 使用独立角色访问 `thesis_ledger_dsa`，结构版本为 9。复核复用了 P1 至 P4b 的九份回执，从最后一次停写备份复算逐表摘要，并从开发环境按原 ID 复读历史筛选和新增监测。任务已结案，分钟行情与额度的后续验收仍由主仓承接。[现行规格](../../specs/2026-12-01-dsa-postgresql-storage.md#验收标准) · [归档任务](../tasks/2026-12-01-dsa-postgresql-storage.md) · [主仓任务](../../../../thesis-ledger/docs/archive/tasks/2026-12-01-screening-minute-data.md)

## P-AC1　专库身份、幂等写入与按时点读取

隔离实例中，DSA 角色可以在专库写入，向主库写表和建表均被拒绝。腾讯控股 D1 的 66 根未复权五分钟行情重放后仍为 66 份事实，后次同值回执使观察数增至 132。数据库同卷重启后，另一进程在首次可见时刻前一微秒读到 0 根，恰好可见时读到 66 根。末根 16:00 收盘 359.2，EMA20 为 358.792843192。P4b 在开发专库独立核对了 12 月 1 日腾讯控股、中国移动各 21 根的量价、收线及可见时刻。[P1 读写回执](../../evidence/2026-12-01-dsa-postgresql-storage-p1.md) · [P4b 目标环境回执](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md#重启后的业务入口)

## P-AC2　主 SQLite 库处置与业务回读

两库共同停写点为北京时间 04:54:30，迁移 ID 为 `b1efbc6d60b94d1b958d3d4059d7420f`。从宿主留存的 `final-stop.tar` 核对两个 SQLite 文件的 SHA-256，以只读方式逐库枚举用户表，按原列序与 SQLite 类型重算全部行的摘要。54 个表名、行数和源端摘要与正式清单一致，22 张迁入表逐一匹配 P4b 当时记录的 PostgreSQL 行数和摘要。[停写点与备份位置](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md#停写备份与逐表对账) · [54 张表明细](../../evidence/2026-12-02-dsa-postgresql-storage-p4b-tables.json)

| 源库 | 迁入 PostgreSQL | 备份留存 | 退役空表跳过 |
| --- | ---: | ---: | ---: |
| stock_analysis.db，45 表 | 13 表，2,091 行 | 2 表，5 行 | 30 表，0 行 |
| rule-source-monitor.sqlite，9 表 | 9 表，201 行 | 0 | 0 |

主库留存的 5 行为 1 行结构版本和 4 行旧请求预算。另属主仓 PostgreSQL 的 4 张审计归档表由主仓管理。[主库处置](../evidence/2026-12-02-dsa-postgresql-storage-p2d.md) · [审计表用途](../../specs/2026-12-01-dsa-postgresql-storage.md#切换恢复与既有归档)

- 来源与权限按原凭据复读。停写时 OAuth 会话为零行，授权完成与重启中断均有隔离样本。目标环境路由修订为 203，36 项持久化权限内容与切换前相同。[P2a](../evidence/2026-12-02-dsa-postgresql-storage-p2a.md) · [P4b](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md)
- 策略在隔离样本中应用 204 后仍可按原号读回 203。目录已按原游标核对快照、增量、刷新租约及历史失败，目标环境游标为 `generation:50`，60,954 个成员的全量摘要一致。[P2b](../evidence/2026-12-02-dsa-postgresql-storage-p2b.md) · [P2c](../evidence/2026-12-02-dsa-postgresql-storage-p2c.md)
- 汇率按原 ID、币对和日期核对正反向。隔离新增 ID 2 重启后仍可读回，开发环境保有 10 月 16 日 USD/CNY 的 6.676799774169922。[P2d](../evidence/2026-12-02-dsa-postgresql-storage-p2d.md) · [P4b](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md)

## P-AC3　监测调度、失败历史与资料版本

9 张监测表保留配置、调度、运行与失败、版本、最新状态、快照和覆盖记录。隔离定时样本在排队后重启仍按原 ID 领取，同一轮只结算一次。领取后中断的另一轮到期保留 `interrupted/lease_expired`，旧持有者重复结算被拒。资料接口按身份与摘要读回正文、版本差异和不可用原因；同一资料缺口的并发请求只执行一次检查，重启后可读回版本与覆盖。目标环境原监测运行 `00a890b8-6a6e-4acc-9911-0796e188945c` 保留 7 份资料中 2 份不可用的历史结果。[P3a 调度与失败记录](../../evidence/2026-12-02-dsa-postgresql-storage-p3a.md) · [P3b 正文与覆盖](../../evidence/2026-12-02-dsa-postgresql-storage-p3b.md) · [P4b 业务读回](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md)

## P-AC4　回退边界、旧筛选及切换后新增写入

| 场景 | 停写时的增量 | 恢复与核对结果 |
| --- | --- | --- |
| P4a 隔离演练 | 从增量包复核到 3 条写入，分别属于汇率、监测运行和运行元数据。另在分钟专库重放中国移动 36 根实源收线。 | 中断重跑后迁移完成。两个 SQLite 库从冻结副本重放增量，恢复后读到新汇率 ID 2 和原监测运行 ID。分钟事实继续从 PostgreSQL 读回。包摘要为 `47225270fd0282e54e004aa05ceeb4460d90c30d57178813e94817c19c936604`。[演练回执](../../evidence/2026-12-02-dsa-postgresql-storage-p4a.md#停写增量与回退) |
| P4b 开发环境首次实际回退 | 04:49:22 取得停写备份。服务启动时发生控制存储类继承顺序冲突，正式入口退出 1。实查该次增量包，54 项新增、修改和删除均为零。 | 正式入口已保全增量并恢复两个 SQLite 库。首次部署的 `before.json` 与 `restored.json` 全部相同。包摘要为 `f4238acf543aeedb9d26306144afa4e7b244f48e05cdca53587dd3eb5b35cbfb`。[实际回退回执](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md#首次失败与恢复) |
| P4b 开发环境第二次切换 | 修复后重新停写、备份和对账。正式入口退出 0。首笔验收写入前，再次对账的差异为零。 | 重启后的分钟行情、路由、权限、汇率、目录和监测与业务基线一致。服务开放前的只读候选检查在本次切换后另行验证。[目标环境回执](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md) |

本次从 Server 按原 ID 重读两轮，完整响应摘要分别与 P4b 留存值一致。两轮均为 v1、应扫 2 只、已判断 2 只、待更新 0 只。`47e52b3b-3c90-4cc8-af92-ae5a3a845c5d` 命中 1 只，`4734da21-54e2-4f9d-9d26-ceb6da63e823` 命中 2 只。[G1 原始筛选回执](../../../../thesis-ledger/docs/evidence/2026-12-01-strategy-editor-screening-g1.md)

切换后的新增监测运行 `900a3871-710d-46db-925a-b48edeca01b8` 在 P4b 由 DSA 接口写入，专库查得同一 ID，旧 SQLite 为 0 行。本次从实际监测接口再次读到终态 `partial`、尝试 1 次、7 份资料中 2 份不可用。P4b 在专库核对了该新轮的两条 HTTP 资料错误。本次复核对开发环境仅执行读取。[新增写入回执](../../evidence/2026-12-02-dsa-postgresql-storage-p4b.md#切换后的新增写入)
