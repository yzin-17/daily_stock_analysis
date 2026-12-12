# 竞技场公开网页搜索规格

关联主仓规格：`../../thesis-ledger/docs/specs/2026-11-12-autonomous-model-arena.md`。

## 目标与边界

为竞技场只读研究提供认证的 `POST /api/v1/thesis-ledger/research/search`。按比赛市场选择 `WEB_SEARCH` 独立功能路由，复用现有搜索来源、固定凭据快照、来源启停和有界子进程。各市场使用 STOCK 路由槽表示研究用途，内部市场范围标识不作为证券身份或检索条件。

`WEB_SEARCH` 默认关闭，须由用户在数据路由中明确选择来源并开启。已有 NEWS_SEARCH、NEWS_FEED 及其授权不自动转为网页搜索授权。比赛另有网页搜索开关；两层条件都满足后才取数。来源失败保留稳定原因，不启动公共 SearXNG、不扫描环境并隐式切换来源。

## Tavily 配置

本期沪深、港股、美股的 `STOCK / WEB_SEARCH` 各自只选 `tavily / tavily-news-search`，不配置备用来源。该来源标识沿用原有注册表。网页请求使用 `topic=general`、`time_range=year` 和 `search_depth=basic`，新闻检索保留原有参数。成功空列表、超时、限频和不可用分别处理。

在数据管理中保存 Tavily 的搜索凭据并启用。凭据方法为 `search`，`apiKeys` 为 JSON 字符串数组。控制台已保存的凭据独立于宿主 Shell，密钥轮换后需重新保存。未使用控制台凭据时，DSA 支持的环境变量为 `TAVILY_API_KEYS`。接口见 [Tavily Search](https://docs.tavily.com/documentation/api-reference/endpoint/search)。

## 请求与结果

请求包含市场、检索词和最多十条结果。结果保留实际来源、观察时间、标题、链接、摘要及来源原始发布日期（可缺失）；不将抓取时间当发布日期，不将搜索结果当成交价格。搜索窗口上限为近一年，返回覆盖说明。总执行预算十二秒，来源执行进程必须回收。

## 验收

- [x] 认证、输入范围和请求结果关联。
- [x] 关闭、未选路由、凭据缺失、来源失败和超时分别返回不可用。
- [x] 控制版本或凭据变化阻止发布晚到结果。
- [x] 受控来源验证端到端装配和子进程回收。
- [x] 开发环境部署与 Tavily 三市场真实搜索通过，见[验收记录](../archive/tasks/2026-11-12-research-public-search.md)。
