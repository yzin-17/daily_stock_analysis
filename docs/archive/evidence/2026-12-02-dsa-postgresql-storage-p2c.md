# P2c 证券目录代次、刷新任务和消费者确认

2026 年 12 月 2 日，开发 DSA 的只读 SQLite 事务冻结了三张目录表。临时副本 33,849,344 字节，完整性检查为 `ok`。按原主键导入隔离 PostgreSQL 结构 v6，三表分别为 5 个代次、1,670 个刷新任务、1 条消费者确认。单独对账及重复导入的行数和全部列均一致。[迁移任务](../tasks/2026-12-01-dsa-postgresql-storage.md) · [隔离验证程序](../../../scripts/local-runtime/verify-catalog-postgres.py)

## 快照和增量

源和目标使用相同的目录合同。完整快照接口接受当前代次游标，增量接口接受任一留存的代次游标。验收按每页 500 条分批比较返回内容，保留已有的代次游标语义。历史快照从对应的代次记录读取并校验条目唯一性、顺序和内容摘要。表中增改与删除均相对于代次 50。[目录合同](../../../src/services/thesis_ledger_catalog_contract.py)

| 原游标 | 快照条目 | 对账页数 | 增改条目 | 删除条目 |
| --- | ---: | ---: | ---: | ---: |
| generation:46 | 59,144 | 119 | 2,302 | 365 |
| generation:47 | 59,157 | 119 | 2,294 | 361 |
| generation:48 | 59,155 | 119 | 2,294 | 359 |
| generation:49 | 58,992 | 118 | 2,085 | 5 |
| generation:50 | 60,954 | 122 | 0 | 0 |

两侧每个原游标的增量元数据、增改及删除内容均一致。分别把四份非空增量应用到起点快照，所得目录均与最新快照逐页相等。当前游标的增量为空，过期游标 `generation:0` 在两侧都返回 `CATALOG_CURSOR_EXPIRED`。消费者 `thesis-ledger` 的原确认记录逐字段相同，包含代次 50、游标、校验值及确认时间。

## 历史任务和租约恢复

在隔离专库同卷重启、验证程序换进程后，从目录任务查询入口按全部原运行 ID 复读，51 次成功、1,618 次失败、1 次超时。查询结果与源行的业务投影相等，含范围、原错误、创建与更新时间、持有者和租约。最近一条失败为 `1ec96d8c-aa66-42f7-afc8-e2665bcad9b9`，原错误为 `catalog_all_providers_unavailable`。

| 阶段 | 受控 CN 刷新结果 |
| --- | --- |
| 重启前 | 已领取运行 `af4e6a79-c5fd-4786-aa8d-233024bc7be9`，持有者为 `p2c-before-restart`，原租约截止为北京时间 12 月 2 日 04:01:14.574678。 |
| 重启后，受控时钟置于原截止前 1 微秒 | 原 ID、持有者和截止时间原样读回。启动恢复返回空队列，重复触发复用原运行，其他持有者无法执行。 |
| 时钟推进至原截止时刻 | 原运行保留 `timeout / CATALOG_JOB_LEASE_EXPIRED`。重复恢复均返回同一个待执行 ID，旧持有者不能发布目录。 |
| 目录执行器启动 | 执行器从持久记录领取 `fe3d9e4d-d987-4685-a006-d126b09f8fe1`，使用内置受控目录发布代次 51。消费者确认读回 `generation:51`，再次恢复队列为空，旧 ID 仍返回原超时。 |

该受控场景使用 CN 刷新范围。既有恢复实现对 HK_US 超时任务保留不同的重排规则。本次开发 DSA 独立只读复查得到最新代次 50、消费者确认 `generation:50`，两个受控运行 ID 在开发库中均为 0 行。[任务事务](../../../src/services/thesis_ledger_control.py) · [目录执行器](../../../src/services/thesis_ledger_catalog_worker.py)

## 执行与验证

从 `thesis-ledger-infra/` 执行以下命令，目标为隔离专库 `dsa_fixture`。`catalog_snapshot` 是冻结的三表 SQLite 副本，`lease_receipt` 是本次两个进程交换受控运行 ID 和原租约的私有临时文件。命令退出 0，隔离主库对照值仍为 42，入口完成容器和临时卷回收。迁移工具使用 `--batch catalog`。[隔离编排](../../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs) · [迁移程序](../../../scripts/local-runtime/migrate-provider-postgres.py)

```bash
dsa_python=../daily-stock-analysis/.venv/bin/python
verify=../daily-stock-analysis/scripts/local-runtime/verify-catalog-postgres.py
node scripts/isolated-dsa-postgres.mjs -- \
  "$dsa_python" -B "$verify" prepare "$catalog_snapshot" "$lease_receipt" --reprepare \
  "$dsa_python" -B "$verify" verify "$catalog_snapshot" "$lease_receipt"
```

目录任务、合同和控制回归 30 项通过，目录生命周期、范围、目录服务和清单兼容回归 577 项通过。另一隔离 v6 实例使用 D1 离线回执复读 66 根行情，末根 EMA20 为 358.792843192。开发环境的停写、备份、迁移和正式切换仍归 P4b。
