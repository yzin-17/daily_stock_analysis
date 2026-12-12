# P2b 策略、历史修订、精确准入与来源健康

2026 年 12 月 2 日，使用开发 DSA 的同一 SQLite 读事务快照，在隔离 PostgreSQL 结构 v5 验证了消费者 `thesis-ledger` 的四张表。隔离库应用受控修订 204 后，按原号读回的 203 保留所有原字段。验收结束后从运行中的开发 DSA 只读复查，其生效修订为 203，开发历史中的 204 为 0 行。[迁移清单](../tasks/2026-12-01-dsa-postgresql-storage.md)

## 快照及逐表结果

前次中断留下的文件为 0 字节，没有业务表。重新用 `mode=ro` 读取开发容器的 `/app/data/stock_analysis.db`，在一个读事务内复制 P2a 五表、P2b 四表和旧请求预算表。新快照 3,231,744 字节，`PRAGMA integrity_check` 为 `ok`，十张表均存在。临时文件位于本机私有目录，权限为 0600。

| 目标或用途 | 源行数 | 对账结果 |
| --- | ---: | --- |
| 生效策略 | 1 | 消费者、修订 203、请求 ID、启停和 148 条路由一致。重新计算的生效投影核对目标顺序、可用状态和原因，仅排除每次计算产生的时刻。冻结投影内的原时刻逐字段核对。 |
| 修订历史 | 202 | 按原消费者和修订号读回整行，含原配置、冻结投影、错误、请求 ID 与创建时间。范围 1–203，源快照缺 167，迁移保留原号。 |
| 精确路由准入 | 12 | 按消费者、规范路由键、来源及上游取回证据、范围、凭据修订和有效期。原记录状态均为 admitted，同一核对时点实际有效 1 条、过期 11 条。两侧运行时按当前凭据及适配计算均匹配 1 条。HiThink 的原凭据修订在两侧均匹配。 |
| 来源健康 | 136 | 按原来源、能力、资产类型及上游组成的范围键逐行核对。16 行带错误码，全部保留原检查时刻、错误码、连续失败次数和熔断状态。最新一条为 AKShare／东方财富的股票实时报价，`not_covered`，北京时间 12 月 1 日 14:36:39.228407。 |
| 已退出在线记账的旧预算 | 4 | 按原主键排序后在本机私有留存文件逐行回读。文件为 DSA 的 `var/acceptance/dsa-postgresql-p2b/20261202/legacy-request-budget.json`，SHA-256 为 `10f0ee13ca0c482703a828b43089deba32a5e52d86c87bbf0f87a559bc841b91`。目标结构仅创建上述四张 P2b 表。 |

## 换版与独立回读

隔离专库同卷重启并重复准备结构后，先对账再重复导入，四表行数及内容一致。通过与 SQLite 共用的 `apply_policy_v3` 对隔离库提交修订 204，将总开关从开启改为关闭，保留原路由。重放相同 204 得到幂等结果，重交 203 得到 `STALE_REVISION`。新建读取实例按原消费者和修订 203 取得完整旧行，同时读回 204 的新状态及冻结投影。查另一消费者的 203 为空。所查路由切换前的缓存代次与源快照一致，开关变化后的代次为 204。[策略读写](../../../src/services/thesis_ledger_control.py) · [专库入口](../../../src/data/provider_postgres.py)

## 执行与覆盖

执行目录为 `thesis-ledger-infra/`，使用仓库已有的临时 PostgreSQL 编排，目标为 `dsa_fixture`。下列命令退出 0，隔离主库样本仍为 42，入口完成容器与卷清理。`source_snapshot` 指向本次冻结的 SQLite 副本。涉及密钥的比对只在本机进程内完成。四表再迁移使用 `migrate-provider-postgres.py --batch policy`，P2a 五表用默认的 provider 批次。[隔离编排](../../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs) · [迁移程序](../../../scripts/local-runtime/migrate-provider-postgres.py) · [P2b 业务核验](../../../scripts/local-runtime/verify-policy-postgres.py)

```bash
dsa_python=../daily-stock-analysis/.venv/bin/python
verify=../daily-stock-analysis/scripts/local-runtime/verify-policy-postgres.py
node scripts/isolated-dsa-postgres.mjs -- \
  "$dsa_python" -B "$verify" import "$source_snapshot" --reprepare \
  "$dsa_python" -B "$verify" verify "$source_snapshot" --key-env .env
```

策略、准入、功能路由与运行时的 62 项定向回归通过。另在独立 v5 实例离线复读 D1 的 66 根行情，末根 EMA20 为 358.792843192。开发环境停写、最终备份、业务切换与整套恢复仍由 P4 负责。
