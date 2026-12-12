# P2a 来源配置、凭据与权限的隔离迁移

2026 年 12 月 2 日，以开发 DSA 的 SQLite 一致性快照完成五表迁移。迁入隔离 PostgreSQL 后同卷重启、重做结构准备、只读对账、重复导入以及业务复读均通过。开发环境的控制数据继续由 SQLite 提供。[迁移任务](../tasks/2026-12-01-dsa-postgresql-storage.md)

## P2a 与 M5 的依赖

M5 从现行路由读取来源配置，跟踪消费的是 DSA 分钟行情，判断结果存于主仓。P2a 的输入是同一快照里的五张来源控制表、原来的密钥配置及适配修订。五表的键为来源 ID、会话 ID 或路由身份。隔离导入及权限匹配均未使用 M5 的运行 ID、收线、触发计数或富途名额。两项工作可并行。在线修改来源配置时的生效策略投影还涉及 P2b，开发控制面的正式切换归 P4b。[控制配置保存](../../../src/services/thesis_ledger_control.py) · [分钟任务](../../../../thesis-ledger/docs/archive/tasks/2026-12-01-screening-minute-data.md)

## 快照与对账

在运行中的 DSA 容器内对 `/app/data/stock_analysis.db` 以 `mode=ro` 开启一个 SQLite 读事务，从同一快照取五张表到内存，再输出为本机权限 0600 的临时 SQLite 副本。回执仅保留计数及业务匹配结果。切换时应重新对当时的停写快照执行同一批次。

| 表 | 源端及目标行数 | 复读结果 |
| --- | ---: | --- |
| 来源配置 | 11 | 6 份密文按原密钥版本解密。历史来源 `nvidia-news` 保留旧行，新旧存储对其业务读取均返回 `UNKNOWN_PROVIDER`。 |
| 来源移除标记 | 0 | 目标结构存在，源端及目标均为空。 |
| OAuth 会话 | 0 | 按快照迁入零行，在隔离目标另建受控会话验证授权和恢复。 |
| 账号权限 | 4 | 3 份报告及本表私有身份校验记录。富途 4 项、TickFlow 16 项、Tushare 16 项，按当前凭据和端点匹配的完整内容一致。 |
| 精确资格验证 | 48 | 47 条路由验证及本表独立的私有身份校验记录。按原凭据和适配修订复读，47 条均保留原验证状态和证据。 |

迁移在一个 PostgreSQL 事务内完成。每表比较全部行和全部列，包括原密文、版本、时间和二进制校验数据。同卷重启后，先单独对账，再重复执行导入，五表内容和行数均一致。[迁移程序](../../../scripts/local-runtime/migrate-provider-postgres.py) · [结构 v4](../../../src/data/minute_postgres.sql)

## 业务复读与故障验证

- 受控长桥授权将凭据密文与会话成功状态一起提交。通过新连接读回原令牌。另一项未完成会话由独立进程执行恢复，查询得到 `OAUTH_RESTARTED`。
- 在同一 PostgreSQL 事务内更新受控 TickFlow 凭据，尝试保存绑定旧凭据的报告，得到 `PROVIDER_CREDENTIAL_CHANGED`。事务回滚后，旧凭据版本及整份报告仍可读。使用匹配的新凭据和受控报告重试，两者同时可读。再单独换一次凭据后，该报告失效。
- 首次迁移后的业务校验遇到已退出清单的历史来源。补充对照前后业务读取和原行留存后通过。凭据、OAuth、TickFlow 与 Tushare 定向回归 101 项通过。首轮有 8 项因默认数据库路径未隔离而失败，改用临时 `DATABASE_PATH` 后整组通过。
- 在另一隔离实例离线复跑 P1 的 D1 样本。结构 v4 下写入、重放、同卷重启后，首次可见前和恰好可见时分别取得 0 和 66 根。末根收盘价 359.2、EMA20 为 358.792843192。[D1 复读命令](../../evidence/2026-12-01-dsa-postgresql-storage-p1.md#执行环境和复读命令)

## 执行入口

在 `thesis-ledger-infra/` 运行以下命令。`source_snapshot` 指向仅本机可读的 SQLite 快照。隔离编排生成临时角色口令，随机回环端口连接独占容器，复读后回收容器和卷。密钥仅用于进程内验证。迁移及独立复读命令退出 0，既有隔离主库校验值仍为 42。业务验证使用此轮开发快照的账号名单及另建的受控配置。[隔离编排](../../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs) · [业务验证程序](../../../scripts/local-runtime/verify-provider-postgres.py)

```bash
dsa_python=../daily-stock-analysis/.venv/bin/python
dsa_scripts=../daily-stock-analysis/scripts/local-runtime
node scripts/isolated-dsa-postgres.mjs -- \
  "$dsa_python" -B "$dsa_scripts/migrate-provider-postgres.py" "$source_snapshot" --reprepare \
  "$dsa_python" -B "$dsa_scripts/verify-provider-postgres.py" read "$source_snapshot" --key-env .env
```
