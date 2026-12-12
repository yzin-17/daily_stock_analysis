# 竞技场公开网页搜索实施任务

> **2026-12-12 结案归档** · 约定范围已验收
>
> 最终核对涵盖有界搜索、权限与开关、超时处理和三市场 Tavily 真实回包。开发环境搜索验收通过，未创建比赛或调用模型。

规格：[公开网页搜索](../../specs/2026-11-12-research-public-search.md)。主仓见[自主交易竞技场归档](../../../../thesis-ledger/docs/archive/tasks/2026-11-12-autonomous-model-arena.md)。

- [x] 搜索请求与响应合同、独立路由绑定。
- [x] 复用固定凭据及有界来源执行，不隐式启用来源。
- [x] API 认证和关闭、失败、超时、晚到结果测试。7 项定向测试及 28 项相关回归通过；实际来源尝试次数随结果与失败返回。
- [x] 主仓消费、模型工具和设置显示联动。主仓 build、6 项工具测试及受控 SDK 闭环通过。
- [x] 沪深、港股和美股仅配置 Tavily。网页检索使用基础搜索及近一年窗口，遵守调用方总时间预算。
- [x] 开发环境部署与三个市场的真实搜索验收。

## 2026-12-12 开发环境验收

初查时，开发 DSA 已登记搜索端点，生效策略 203 的 148 条路由中没有 `WEB_SEARCH`。三个市场各有 7 个候选，均为 `credential_missing`，当时未发起搜索。

在 `thesis-ledger-infra/` 使用 Node.js 24.22.2，设置 `DSA_SOURCE_DIR` 指向本次独立源码目录，执行 `./scripts/sync-code.sh dsa`，退出码 0。以开发 DSA 的 695 个在用文件为基础，仅更新 `src/search_service.py` 和 `src/services/thesis_ledger_public_search.py`，未带入工作区其他数据和结构改动。正式兼容预检通过，重启后逐文件校验一致，镜像仍为 `77ee109275b1`。快更只更新容器可写层，容器重建时需重新同步或构建包含本次修改的镜像。

通过主仓数据管理接口保存搜索凭据并启用 Tavily，配置版本 1。以期望版本 203 提交策略 204，保留全部原有路由，新增三条仅选 `tavily / tavily-news-search` 的路由。主仓与 DSA 版本一致，生效策略共 151 条，三条新路由均可用，能力目录在真实查询后均为 `ready / verified`。

使用主仓本机构建的 `LiveResearchTools.execute`、`ResearchPublicSearch.read` 和 `DsaClient.post` 调用开发 DSA 和真实 Tavily。已核对前两个模块及客户端 POST 方法与开发容器一致。关闭比赛搜索开关时工具拒绝执行。开启受控测试参数后，各市场均返回 `ready`、`last_year`，各请求上游 1 次，5 条结果都有标题、链接和摘要。未创建比赛、修改现有比赛或调用模型。

| 市场 | 上海时间 | 检索词 | 返回域名 | 耗时 | 结果 SHA-256 前 16 位 |
| --- | --- | --- | --- | --- | --- |
| 沪深 | 16:26:12 | 上海证券交易所 2026 年 上市公司 公告 site:sse.com.cn | www.sse.com.cn | 3.319 秒 | `ae77ec9349af29ac` |
| 港股 | 16:26:20 | HKEX 2026 market statistics site:hkex.com.hk | www.hkex.com.hk | 4.253 秒 | `5208053126dc1b74` |
| 美股 | 16:26:23 | SEC 2026 EDGAR company filings site:sec.gov | www.sec.gov | 2.877 秒 | `1e6d5954927064d7` |

本地 95 项配套回归通过。补测中首次误以为无凭据可直接启用，实际控制接口返回 `PROVIDER_CREDENTIAL_MISSING`。修正测试后 13 项网页搜索测试全部通过，覆盖仅选 Tavily、无凭据、成功空结果、限频、超时、禁用及凭据轮换后丢弃晚到结果。
