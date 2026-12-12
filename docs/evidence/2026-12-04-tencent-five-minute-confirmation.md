# 腾讯沪深股票五分钟收线确认回放

2026 年 12 月 4 日，以 12 月 3 日盘中原回执回放两只股票。每次观察使用采样进程完成整份响应时的 `finished` 和同一响应的最晚原生标签，沿用 M6 已验的本地可见性口径。原始 `observedAt` 由适配器在投影时记录，早于响应完成。源端的完成标记为空。DSA 将两次带后续标签的同值观察作为本地确认依据，四个价格逐项比较。复验通过后只读核对开发环境路由为修订 203，富途主、AKShare／东方财富备。[规格](../../../thesis-ledger/docs/specs/2026-12-01-screening-minute-data.md#腾讯沪深五分钟收线确认) · [原始回执目录](../../../thesis-ledger/var/acceptance/screening-minute-m6/20261202-cn-sources/)

## 真实观察与确认延迟

12 月 3 日 09:35 收线，以下时间均为北京时间。延迟自收线标签起算。

| 标的 | 首次看见 | 确认可用 | 收线至确认 | 首见至确认 | 确认收盘价 |
| --- | --- | --- | ---: | ---: | ---: |
| 招商银行 600036.SH | 09:35:05.603230 | 09:40:05.499871 | 305.499871 秒 | 299.896641 秒 | 42.00 |
| 北方华创 002371.SZ | 09:35:05.592423 | 09:45:05.488746 | 605.488746 秒 | 599.896323 秒 | 551.60 |

招商银行首次返回即带 09:40 标签，第二次的四价相同。北方华创首次收盘价为 552.00，此时最新标签仍是 09:35。第二次收盘价改为 551.60，第三次才取得第二份带后续标签的相同四价。两只股票 09:40 的价格，截至最后一份回执均只有一次带后续标签的观察，均返回待更新。

## PostgreSQL 时点回读与指标

结构版本 10 的腾讯观察表按证券、收线和本次观察时刻去重，保留原始四价、最晚标签、首次看见与确认可用时刻。显式采集入口为 `collect_five_minute_closes`。按窗口读取用 `read_as_of`，按指定收线读取用 `read_close_as_of`。目标首次出现前及确认前一微秒，单根读取都返回 `pending`，可计算价格为空。确认时刻起返回 `confirmed` 和该版四价。缺数只中断待确认的连续观察。价格修订会重新开始比较，历史判断仍可复读。[采集入口](../../data_provider/tencent_intraday.py) · [存储与查询](../../src/data/tencent_minute_postgres.py)

开盘真实回执只保存抽查标签。指标验收复用前一交易日相同证券的富途未复权 21 根收盘价，按前 20 根均值起算，用第 21 根更新到前收盘 EMA20，再用本轮已确认的腾讯 09:35 收盘价更新。招商银行为 **42.026970522**，北方华创为 **565.079293651**。富途数据只用作本次指标计算的独立预热输入。另从实际腾讯采集函数送入连续 20 根受控样本，第一次观察全部待更新，第二次全部确认，20 个确认价得到 EMA20 首值 **19.5**。[原预热输入](../../../thesis-ledger/var/acceptance/screening-minute-m6/20261202-server-reuse/pg-repeat2.jsonl) · [受控采集测试](../../tests/test_tencent_five_minute_confirmation.py)

## 复读方法与验证范围

执行目录为 `thesis-ledger-infra/`。以下命令使用 Node.js 24、DSA 的 Python 3.12 环境和隔离 PostgreSQL 17。第一进程回放每份样本并重复提交一次，随后重启数据库、重复准备结构，第二进程独立回读两个历史时点。主库哨兵仍为 42，隔离入口回收测试库。回放和受控测试的上游行情请求均为零。[隔离入口](../../../thesis-ledger-infra/scripts/isolated-dsa-postgres.mjs) · [回放程序](../../scripts/local-runtime/verify-tencent-five-minute.py)

```sh
dsa_python=../daily-stock-analysis/.venv/bin/python
verify=../daily-stock-analysis/scripts/local-runtime/verify-tencent-five-minute.py
receipts=../thesis-ledger/var/acceptance/screening-minute-m6
node scripts/isolated-dsa-postgres.mjs -- \
  "$dsa_python" -B "$verify" write "$receipts" --reprepare \
  "$dsa_python" -B "$verify" read "$receipts"
node scripts/isolated-dsa-postgres.mjs -- \
  "$dsa_python" -B -m pytest -q ../daily-stock-analysis/tests/test_tencent_five_minute_confirmation.py
```

两条隔离命令退出码均为 0。受控测试还覆盖乱序回放、同一观察时刻冲突、缺读中断、只有最高价改变、数量变化及历史时点复读。既有分钟存储、已存行情图表和原生分钟来源回归共 43 项通过，DSA 部署载荷 10 项、infra 专库准备 3 项通过。结构版本 10 本次应用于隔离专库，开发环境继续使用原部署。Worker 跟踪和生产路由准入由主仓 M6 后续验收。[主仓任务](../../../thesis-ledger/docs/archive/tasks/2026-12-01-screening-minute-data.md)
