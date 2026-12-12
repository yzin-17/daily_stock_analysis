# P3a 监测调度、历史失败与中断恢复

2026 年 12 月 2 日，从开发 DSA 的 `/app/data/rule-source-monitor.sqlite` 用只读连接和 SQLite 在线备份取得一致副本。副本为 950,272 字节，`integrity_check` 返回 `ok`，SHA-256 为 `1b5477518d6c969b4caaddc8bdcd6ab8272bc15c17dd3959fe77cd298409ed58`。下列导入和受控运行均在临时 PostgreSQL 17 的 `dsa_fixture` 执行。[迁移任务](../archive/tasks/2026-12-01-dsa-postgresql-storage.md) · [逐表规格](../specs/2026-12-01-dsa-postgresql-storage.md#规则来源监测库的逐表迁移清单)

## 源记录与业务回读

| 表 | 迁入行数 | 对账结果 |
| --- | ---: | --- |
| `config` | 1 | 修订 5，已启用，所选来源及顺序一致。 |
| `schedule` | 1 | `0 0 * * 1`，`Asia/Shanghai`。原到期值 1796572800 对应北京时间 12 月 7 日周一 00:00，接口读回 12 月 6 日 16:00 UTC。 |
| `runs` | 19 | 按原 ID 核对完整运行，包括占有者、租约、尝试次数、起止时刻及计数。8 轮成功、11 轮部分成功。 |
| `run_metadata` | 17 | 14 轮手动、3 轮定时。另两轮缺少历史触发记录，回读均为 `unknown`。 |
| `run_failures` | 21 | 17 条 `document_unavailable`、4 条 `document_http_error`。按运行 ID 与资料身份核对名称和错误码。 |

结构 v8 的五张表位于 `rule_monitor`。时间沿用双精度 Unix 秒，保留源端小数精度。对同一副本连续导入两次，再执行只读对账，三次均按主键、行数及所有列核对。用原运行与历史查询逐 ID、逐页（每页 10 轮）比较完整返回值，包括问题筛选。原手动运行 `00a890b8-6a6e-4acc-9911-0796e188945c` 仍为部分成功，包含两条失败详情。[迁移入口](../../scripts/local-runtime/migrate-provider-postgres.py) · [历史投影](../../src/services/rule_monitor_history.py)

## 两轮受控定时任务

在隔离库设置 `35 9 * * *` 和 `Asia/Shanghai`，时钟由样本推进。每个到期点由两个并发调度者使用不同候选 ID 调用原 `schedule_due`。入队、记录触发方式和推进下次到期时间在同一写事务内提交。

| 北京时间 | 实际运行 ID | 结果 |
| --- | --- | --- |
| 12 月 2 日 09:35 | `19a2a632-7789-42f3-8b17-84015a787c0b` | 到期前一秒未入队，到期时只排入一轮，尝试次数为 0。写进程退出，PostgreSQL 同卷重启并重复准备结构，新进程以原 ID 领取，尝试次数变为 1。首次结算成功，再次结算被拒绝。结算后重复调度也未创建新轮。 |
| 12 月 3 日 09:35 | `16aae268-68ba-4243-84d2-e74b6d2b739a` | 独立领取进程在领取事务提交后以 23 中断。09:40:59 新持有者无法领取，原轮仍在运行。09:41:00 原持有者结算被拒，恢复进程检查队列后，原 ID 保留 `interrupted/lease_expired`、结束时刻 09:41 和尝试次数 1。随后重复领取、旧持有者结算及同轮调度均未改变结果。 |

两个到期点各产生一条定时记录，历史总数从 19 增至 21。调度推进至北京时间 12 月 4 日 09:35。事后只读核对开发 SQLite 仍是修订 5、原到期时刻、19 个运行，两个受控 ID 均不存在。[监测存储](../../src/data/rule_monitor_postgres.py) · [隔离验收脚本](../../scripts/local-runtime/verify-monitor-postgres.py)

## 复验入口

在 `thesis-ledger-infra` 目录执行下列命令。`snapshot` 指向一致副本，`receipt` 位于本次隔离验收专用目录，用于传递两个运行 ID。

```sh
python=../daily-stock-analysis/.venv/bin/python
check=../daily-stock-analysis/scripts/local-runtime/verify-monitor-postgres.py
node scripts/isolated-dsa-postgres.mjs -- \
  "$python" -B "$check" prepare "$snapshot" "$receipt" --reprepare \
  "$python" -B "$check" recover "$snapshot" "$receipt"
```

隔离入口退出 0，已有主库样本仍为 42，并回收临时容器及匿名卷。同一入口另行运行 `verify-minute-postgres.py write/read`，结构 v8 重启后读回腾讯 66 根及 EMA20 358.792843192。DSA 的监测存储、调度、运行、历史、快照与执行六组 SQLite 回归共 39 项通过。P3b 接续资料版本、正文和覆盖四表，开发环境切换安排在 P4b。[隔离入口](../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs)
