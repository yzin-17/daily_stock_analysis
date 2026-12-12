# P3b 资料版本、正文、差异与覆盖回读

2026 年 12 月 2 日，用 SQLite 在线备份接口从开发 DSA 的 `/app/data/rule-source-monitor.sqlite` 只读取得一致副本。完整性检查为 `ok`，950,272 字节，SHA-256 为 `1b5477518d6c969b4caaddc8bdcd6ab8272bc15c17dd3959fe77cd298409ed58`，与 P3a 相同。开发环境继续使用 SQLite。[迁移任务](../archive/tasks/2026-12-01-dsa-postgresql-storage.md) · [P3a 回执](2026-12-02-dsa-postgresql-storage-p3a.md)

## 四张表与监测接口

隔离专库结构 v9 的 `rule_monitor` 内先导入同一副本的 P3a 五表以回读历史，再在一个事务内导入下列四表。重复导入一次，再按全部列和行数复核。两个隔离应用分别绑定只读 SQLite 副本和 PostgreSQL，用相同请求经 FastAPI 实际 Control 路由比较完整 JSON 响应。[迁移程序](../../scripts/local-runtime/migrate-provider-postgres.py) · [监测接口](../../api/thesis_ledger_rule_monitor.py)

| 来源表 | 行数 | 核对结果 |
| --- | ---: | --- |
| `versions` | 48 | 对 44 个资料身份读取版本列表。43 个有历史版本，另一身份列表为空。按种类、身份和摘要读取全部 48 个版本。 |
| `latest` | 44 | 状态接口的版本数、最后成功摘要、检查和变化时刻一致。34 项为 `unchanged`，其余 10 项保留 2 条 HTTP 错误和 8 条资料不可用。 |
| `version_snapshots` | 48 | 逐字比对 47 份正文及格式、采集时刻。FINRA PDF 的摘要 `ddac2be95898c8d7fd43c02e5e1d92fd953c2ccb0a5bf312bd5cc4342bd13cd0` 仍返回空正文和 `text_too_large`。 |
| `rule_material_coverage_v1` | 2 | 按原资料身份与两个不同的缓存键核对完整记录。一条保留 2023-08-23 至 2026-11-23 的覆盖和原运行 `ef9d6a69-a8a7-4d2d-82d8-4895444b50eb`。另一条保留 `rule_refresh_incomplete`，没有已核验资料。 |

从 `/api/v1/thesis-ledger/control/rule-monitor/version` 传入原身份、`baseHash` 与 `contentHash`，比对 3 份多版本资料的全部 8 对旧版到新版组合，包括增删行数和逐行差异。历史接口以每页 7 轮读取全部 19 轮和 11 个问题轮次，原运行 ID 及逐资料失败一致，共 4 条 `document_http_error` 和 17 条 `document_unavailable`。

首次隔离导入因一份历史 HTML 含 4 个 U+0000 字符被 PostgreSQL 的 `text` 列拒绝，四表事务回滚。正式结构以 `bytea` 存放正文的 UTF-8 字节，保留 SQL 空值。重验时，原摘要 `cf6fe04c070a012830e28bbe33accf7c548789a229cd52b76651dd007fa73978` 的 176,706 个字符经版本接口逐字一致。[存储结构](../../src/data/minute_postgres.sql) · [版本读取](../../src/services/rule_monitor_versions.py)

## 同一资料缺口并发与重启

受控样本使用中国股票收费资料、同一资料包及控制修订，请求 2026-12-02 的覆盖。第一个按需请求已提交检查占用，停在受控正文读取处；另一个请求进入相同业务入口并读到 `refresh_in_progress`。放行后共抓取 1 次，原有 19 轮增至 20 轮。再次请求直接读回已核验覆盖。部署入口保持现状，样本使用隔离专库及受控文档读取器。[按需检查入口](../../src/services/local_rule_demand_refresh.py) · [覆盖存储](../../src/services/local_rule_coverage_store.py)

| 受控回读项 | PostgreSQL 同卷重启及独立进程复读结果 |
| --- | --- |
| 本轮运行 | `733238f4-99c7-45c3-91d0-608f2e4e8dea`，成功，文档计数 1。 |
| 资料包与正文 | 资料包摘要 `895945694bffef923ec28c8ea40b676cdd7326639843b51b674a12fce393b708`，文档摘要 `db41358ed0522e9e3766bb6a04d798936b266fa3686fb467e9ca13c5aedd23aa`。两份快照均按原身份、摘要读取，含空字符的受控正文逐字一致。 |
| 覆盖与去重 | 已核验至 2026-12-02，覆盖证据指向同一运行及文档摘要。完整覆盖记录的校验摘要为 `86715c7489f61ab163cfdd5b467e384d7c9f4967b6ed8f96120114747f29734b`。新进程请求相同缺口，抓取 0 次，历史仍为 20 轮。 |

## 执行与复验

在 `thesis-ledger-infra` 执行以下隔离入口，`snapshot` 为一致副本，`receipt` 为临时回执路径。入口退出 0，重启前后使用同一匿名卷，主库样本仍为 42，结束后回收隔离容器和卷。[验收脚本](../../scripts/local-runtime/verify-monitor-materials-postgres.py) · [隔离入口](../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs)

```sh
python=../daily-stock-analysis/.venv/bin/python
check=../daily-stock-analysis/scripts/local-runtime/verify-monitor-materials-postgres.py
node scripts/isolated-dsa-postgres.mjs -- \
  "$python" -B "$check" prepare "$snapshot" "$receipt" --reprepare \
  "$python" -B "$check" read "$snapshot" "$receipt"
```

DSA 的监测、按需覆盖和美股规则消费八组回归共 72 项通过。结构 v9 的 D1 隔离回归重启后读回腾讯 66 根及 EMA20 358.792843192。验收后只读检查开发 SQLite，仍为 19 轮，四表分别为 48、44、48、2 行，受控运行 ID 在开发库中为零条。
