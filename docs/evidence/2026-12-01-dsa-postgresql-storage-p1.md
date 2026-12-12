# P1 专库与腾讯控股分钟行情回读

2026-12-01，DSA 在隔离的 PostgreSQL 17 实例准备了独立数据库和应用角色。写进程结束后，编排入口重启 PostgreSQL，核对同一数据卷并再次准备结构。独立读进程通过 DSA 存储接口取得原来的 66 根。末根于香港时间 16:00 收线，首次实际可见于 18:49:58.721354。本次复用了两份富途回执，上游请求为 0。[P1 任务](../archive/tasks/2026-12-01-dsa-postgresql-storage.md) · [D1 原始取证](../../../thesis-ledger/docs/evidence/2026-11-30-strategy-editor-screening-d1.md#ema20-与可见性)

## 执行环境和复读命令

执行目录为 `thesis-ledger-infra/`。宿主 Node.js 24.22.2，DSA 虚拟环境 Python 3.12.16，psycopg 3.3.9。使用本机镜像 `postgres:17-alpine`，镜像 ID 为 `sha256:266d3c257594e195b309ae9d1805e54c788f1d7b375f56bf6c367aac6c917e7b`。隔离入口只发布到回环地址的随机端口，使用独占匿名卷和本轮生成的口令。退出时按标签与完整容器 ID 回收，确认匿名卷已清理。命令退出码为 0。[隔离入口](../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs) · [业务验证程序](../../scripts/local-runtime/verify-minute-postgres.py)

```bash
cd /Users/yzin/code/thesis-ledger-workspace/thesis-ledger-infra
dsa_python=../daily-stock-analysis/.venv/bin/python
dsa_check=../daily-stock-analysis/scripts/local-runtime/verify-minute-postgres.py
d1_receipts=../thesis-ledger/var/acceptance/screening-input-d1
node scripts/isolated-dsa-postgres.mjs -- \
  "$dsa_python" -B "$dsa_check" write "$d1_receipts" --reprepare \
  "$dsa_python" -B "$dsa_check" read "$d1_receipts"
```

输入为 `00700.HK`、`XHKG`、股票、常规时段、原生 5 分钟未复权，实际来源为 `futu/futu`，生效策略修订为 203。通过 SHA-256 校验两份原文件后，将各自的 DSA 响应交给存储入口。

| 观察 | 原回执请求 ID | 香港时间 | 文件 SHA-256 |
| --- | --- | --- | --- |
| D1 首选 | `c52f84a5-ea27-4577-95c8-48a784339ebe` | 18:49:58.721354 | `f98574f24c9a48abd481f124368c4de053583f7e0f095f19cb22dc1235f2d4bb` |
| 后次同值 | `b51816f1-6808-4c51-ae38-e4fd7e6d7e1f` | 18:50:15.642483 | `ade7a9881f6c1fba7bbc1ac6228e17dda42e253fc04259e3695b01395162222e` |

## 写入与独立进程读取

| 步骤 | 已存行情事实 | 已存观察 | 按判断时点可见 |
| --- | ---: | ---: | --- |
| 写首份回执 | 66 | 66 | |
| 重放同一份回执 | 66 | 66 | |
| 写后次同值回执 | 66 | 132 | |
| 写进程 16573 结束，数据库同卷重启，读进程 16727 打开连接 | 66 | 132 | 收盘时 0 根，18:49:58.721353 为 0 根，18:49:58.721354 为 66 根，18:50:15.642483 仍为 66 根 |

读进程逐根核对了香港交易日、来源时间标签、收线、开高低收、成交量额、完成状态、价格口径、实际来源及输入指纹。两次可见读回的完整行相等，每根保留首份回执的可见时刻。以读回的收盘价计算 EMA20，第 20 根初值为 354.15，16:00 末根收盘价为 **359.2**，EMA20 为 **358.792843192**。

## 权限与更正

DSA 的应用角色拥有隔离专库中的行情表，可以登录、写入及读取，结构版本为 1。该角色没有超级用户、建库、建角色、复制或绕过行级权限的能力。用同一角色连接隔离主库，向既有表写入及在主库建表均收到 PostgreSQL 的权限拒绝。两次准备结束后，主库预置记录仍可读出 42。[专库准备](../../../thesis-ledger-infra/scripts/runtime/dsa-postgres.sql) · [DSA 结构](../../src/data/minute_postgres.sql)

另用受控来源在同一根收线上先写 359.2，随后写稍晚的 359.2，再并发补入两次位于中间时刻的 359.1。按三个时点依次读回 359.2、359.1、359.2，数据库有两份行情事实、三次观察。同一时刻再提交互相冲突的价格时整窗回滚，连同本次顺带提交的另一根也未落库。[写入与可见性查询](../../src/data/minute_postgres.py)

定向回归通过 DSA Python 用例 79 项、DSA 部署载荷与兼容性用例 10 项、infra 数据库和更新用例 17 项。结构 SQL 纳入镜像兼容性检查，修改结构会要求完整更新。[分钟读写回归](../../tests/test_minute_postgres.py) · [部署合同回归](../../scripts/deployment/dsa-code-payload.test.mjs) · [隔离与更新回归](../../../thesis-ledger-infra/scripts/dsa-postgres.test.mjs)

## M1 接手

隔离入口向子进程提供 `DSA_POSTGRES_HOST`、`DSA_POSTGRES_PORT`、`DSA_POSTGRES_DB`、`DSA_POSTGRES_USER` 和 `DSA_POSTGRES_PASSWORD`。可保留上面命令的写阶段，将 `--reprepare` 后的程序换为 M1 的应用验收进程，在同一专库复用该窗口。DSA 使用 `write_window(response, exchange="XHKG")` 写入，按 `MinuteSeries`、含首尾的收线区间和带时区的 `as_of` 调用 `read_window(series, start, end, as_of=...)`。每行含 `closed_at`、`available_at` 和来源修订。M1 接入现有行情入口后，再验证完整命中的上游调用数及缺数返回。目标开发环境切换按 P4b 另行验收。[主仓 M1 任务](../../../thesis-ledger/docs/archive/tasks/2026-12-01-screening-minute-data.md) · [DSA 存储入口](../../src/data/minute_postgres.py)
