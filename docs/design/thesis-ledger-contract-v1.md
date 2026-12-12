# ThesisLedger 当前契约与版本入口

DSA Fork 通过独立的 ThesisLedger 路由向同级主仓提供行情和量化能力。这些路由不改变 DSA 原生 `/api/v1` 接口，也不依赖管理员 session。

当前依赖事实和可交易性来源分别由 `src/services/thesis_ledger_dependency_facts.py`、`src/services/thesis_ledger_tradability_provider.py` 拥有，当前响应使用合同版本 1。旧模块路径、转导别名及无消费者的旧 Bar 夹具已删除；原生来源单位格式、映射证据和不可变修订标识继续校验。主仓消费者与最终目标验收见相邻仓 `docs/tasks/evidence/2026-10-02-canonical-final-completion.md`。

## 版本与部署边界

本页记录当前源码的版本入口。Control 写入使用 dsa-control-v1 路径与信封。

| 范围 | 源码入口 | 约束 |
| --- | --- | --- |
| dsa-data-v1 | `POST /api/v1/thesis-ledger/market/bars` | 精确路由、有效价格与调用模式对应的窗口校验；基础价格配置与高级能力准入分别判定 |
| 指标计算 | `POST /api/v1/thesis-ledger/market/indicators/calculate` | 纯计算要求 `contractVersion: 1`，校验完整输入指纹 |
| 交互图表 | `POST /api/v1/thesis-ledger/market/chart-bars` | 可含未收盘条目，不提供回测覆盖证明 |
| 事件 | `POST /api/v1/thesis-ledger/market/events` | 独立事件请求契约，不由价格序列推断事件完整性 |
| 研究复核输入 | `GET /api/v1/thesis-ledger/research/observation-price-inputs` | Data Token；单个沪深股票、固定历史窗口，回传 BaoStock 原始日线、除权除息与复权因子 |
| 沪深收盘截面 | `GET /api/v1/thesis-ledger/market/close-snapshot` | Data Token；按交易日与股票／ETF 类型读取 BaoStock 批量日线及实际字段覆盖 |
| 沪深行业成分 | `GET /api/v1/thesis-ledger/market/cn-industry-snapshot` | Data Token；最近一期 BaoStock 行业分类、证券身份及缺项 |
| 沪深概念成分 | `GET /api/v1/thesis-ledger/market/cn-concept-snapshot` | Data Token；同花顺概念的当前成分、来源时间和实际取数时间 |
| 沪深行业资讯 | `POST /api/v1/thesis-ledger/market/cn-industry-news` | Data Token；按最近一期 BaoStock 行业成分核对明确归属，区分成分覆盖、来源窗口和中断 |
| 沪深盘中截面 | `POST /api/v1/thesis-ledger/market/intraday-snapshot` | Data Token；同花顺股票分页或按完整沪深代码读取 ETF 批量快照 |
| dsa-control-v1 | `/api/v1/thesis-ledger/control/*` | 握手、Provider、策略、路由能力、Catalog Job 与 ACK 使用独立 Control Token；写入使用当前 Control 信封 |
| 标的目录 | `/api/v1/thesis-ledger/catalog/*` | 快照和增量使用 Data Token、版本 1 与 generation/checksum/cursor |

ThesisLedger 独立入口由 `api/data_app.py` 挂载。Control 握手要求独立 Control Token，信封包含 `contractVersion: 1`、`consumer: "thesis-ledger"`、非空 `requestId` 和 `contract: "dsa-control-v1"`。`GET /api/v1/thesis-ledger/capabilities` 声明支持的数据协议版本，不代表任何真实来源已准入。

infra 的 `compatibility.json` 现以单一 `dsa.dataContract=dsa-data-v1`、`dsa.controlContract=dsa-control-v1` 组合及协议/正向业务 smoke 作为发布要求。协议 smoke 成功不能读作真实行情、回测或 AI 验收成功；正向业务 smoke 仍不能替代 Server/Worker 与客户端链路。2026-10-03 已通过官方代码同步完成当前目标更新，真实普通回测与冻结重放通过；见主仓 `docs/tasks/evidence/2026-10-03-common-price-baseline.md`。代码同步只更新容器可写层，不构成新镜像发布。

基础 ETF 日线 `hithink/fund-market-historical/qfq` 与 `tencent/tencent/none,qfq,hfq` 按适配能力、启用状态、必要凭据和精确路由就绪，取消逐标的、逐窗口和短期有效的人工 RouteAdmission 前置。公共层从实际 Bar 与日历整理日级状态；缺日按显式研究假设不交易。以下“准入”要求继续适用于其他高级能力，不能重新成为上述基础价格路径的申请手续。

## 沪深行业资讯

请求包含 `requestId`、`industryCode`、`providerId`、`publishedStart` 和 `publishedEnd`，合同版本为 1。发布时间使用带时区的闭区间，最长 48 小时。选择 `hithink` 时必须指定一只属于该行业的沪深股票 `symbol`。选择 `cls` 时按全市场快讯读取。行业成员及分类日期来自最近一期 BaoStock 截面。

每次请求使用当前路由中的指定来源，最多读取六页，每页十条，共用可配置的新闻读取预算 `requestBudgetMs`。同花顺只沿原来源游标续读。返回原文入口和 `attribution.memberSymbols`，归属依据为公开身份核验后的个股时间线。财联社快讯缺少明确证券关联时计入 `unattributedCount`，没有归属的快讯不会出现在板块条目里。

`coverage.window.complete` 表示本次来源和请求窗口的覆盖，`membersWithCompleteWindow` 列出有完整窗口的成分，`totalMembers` 来自 BaoStock 已确认的板块成员。行业整体覆盖不足时为 `partial`。来源首屏失败时为 `unavailable`，续页失败仍返回此前的合格条目并保留错误与窗口缺口。

## 沪深讨论样本

`GET /api/v1/thesis-ledger/market/cn-discussion-sample` 默认读取东财公开总版前五页。传入 `source=xueqiu` 时使用 DSA 进程环境变量 `CN_OPEN_DATA_API_KEY` 读取 CnOpenData 的雪球股票讨论。同一批查询读取北京时间前天和昨天各自 10:00 至 10:01 的原始发帖样本，每日最多两页，每页 200 条。

雪球样本返回取数时段、已读页数、条目数量、帖子 ID、交易所代码和原文地址。读取中断或达到页数上限时保留已读样本并标记缺口。缺少凭据时返回 `not_configured`。部署工作区通过 infra 的 Compose 环境变量将凭据传给 DSA。

## 研究复核输入

参数为 `symbol`、`start`、`end`。窗口闭区间最长 63 个自然日，末日在当前北京时间日期之前。一次有界 BaoStock 会话读取未复权日线、指定区间的复权因子和涉及年份按实施日期查询的完整除权除息记录。日期不齐时返回 `window_unavailable`；成功响应保留原始字段、查询年份和 `observedAt`。该时刻是实际取得资料的时间。ThesisLedger 使用冻结交易日历核对价格和公司行动，计算后的观察版本保存证据。该专用来源独立于普通行情路由。

## 沪深收盘截面

参数为 `tradeDate`（北京时间的 `YYYY-MM-DD`）及 `assetType`（`STOCK` 或 `ETF`）。入口先通过已核验日历确认该日收盘，再发起一次对应类型的 BaoStock 公开批量查询。依赖 SDK 提供 `query_daily_history_k_AStock` 和 `query_daily_history_k_ETF`，目标运行态已核验 `00.9.40`。响应使用现行 `contractVersion: 1`，包含 `closeAt`、`priceAdjustment: "unadjusted"`、实际数据集和完成读取的 `source.observedAt`。原始结果缺少精确发布时间，`source.publishedAt` 为 `null`。

`items` 以 `symbol` 标识沪深证券。`close` 和来源 `previousClose` 为人民币计价，`amount` 为人民币元，`volume` 为股票股数或 ETF 份数，`pctChange` 与 `turnoverRatePct` 均以百分比表示。数值以原精度十进制字符串返回，空值为 `null`，保留零值与停牌记录。换手原值可以大于 100%，分母口径随来源解释。

`coverage.scope: "source_only"` 表示单次来源返回范围。`sourceRows` 包括 `excludedOutsideScope` 的北交所记录，`byExchange` 按沪深分别计数。`hasTrade` 要求正常交易且量额为正，用于成交额覆盖。`eligibleByField.pctChange` 还要求正收盘价、正来源前收与可用涨跌幅，`eligibleByField.turnoverRatePct` 还要求有来源换手率。覆盖外的证券以独立目录对账。空回包、来源失败、重复证券或无效字段会返回错误；休市、未来日期或尚未收盘返回 422。每个证券类型同时处理一次读取，复用 SDK 子进程的 45 秒时限。

## 沪深行业成分

`GET /api/v1/thesis-ledger/market/cn-industry-snapshot` 使用现行 Data Token，读取 BaoStock `query_stock_industry` 的最近一期沪深股票行业分类。接口不接收日期参数。`updatedOn` 来自同一期记录的 `updateDate`，`source.observedAt` 是实际读完的时刻。`classification` 保留来源分类标准，`items` 逐行提供 `symbol`（如 `600000.SH`）、`name` 和原始 `industry`。行业空白返回 `null`。

## 沪深概念成分

`GET /api/v1/thesis-ledger/market/cn-concept-snapshot?conceptCode=885545.TI` 使用现行 Data Token。DSA 先按同花顺 `cn_concept` 目录验证概念代码和名称，再读取 `ths-stock-list` 当前成分。两次读取复用当前同花顺配置和共享请求预算。`items` 保留原名单的沪、深、北交所代码与简称。`source.sourceTimestamp` 为名单回包的数据时间，`source.observedAt` 为实际取数时间，`source.effectiveDate` 保留空值。接口只接受当前概念代码，历史成分暂不回填。

`coverage` 列出来源总行数、沪深分别返回及已分类的家数、沪深未分类家数和范围外行数。覆盖指来源回包，原始分类可用于与行情截面对账。分页未完成返回来源不可用，重复代码以及混期或混用分类标准返回响应无效。该入口提供当前行业快照，概念和历史分类使用独立数据合同。[BaoStock 行业分类说明](https://www.baostock.com/mainContent?file=stockIndustry.md)

## 港股收盘截面

`POST /api/v1/thesis-ledger/market/hk-close-snapshot` 接收 `tradeDate`（香港时间的 `YYYY-MM-DD`）、`assetType`（`STOCK` 或 `ETF`）及可选的 `directorySymbols`（对应类型的完整 `.HK` 柜台代码数组）。入口使用现行 Data Token 和富途已启用的 OpenD 配置。用已核验的香港交易日历筛选交易日，`closeAt` 表示日历会话结束时间。SDK 读数前后均确认 `CLOSED`，子进程在 25 秒内完成，快照每批最多 400 个柜台，与单标的报价共享 OpenD 快照预算。上游返回更新的交易日、当日无可用成交或市场尚未进入 `CLOSED` 时读数失败。这个端点只读取富途最新快照，历史已保存的截面由 Server 读取。[富途快照](https://openapi.futunn.com/futu-api-doc/quote/get-market-snapshot.html)

证券范围以前述请求取得的港交所名单为参考。股票限 `Equity`，ETF 限 `Exchange Traded Funds`，按柜台代码与富途对应类型目录相交，剔除已确认晚于交易日上市的柜台。本地目录仅参与对账，缺口列在 `coverage.missingFromLocalDirectory`。省略目录时该值和各行 `inLocalDirectory` 为 `null`，空数组表示已对账且本地没有任何匹配项。`coverage` 同时保留参考名单日期、币种分布、富途目录缺项与快照少返。[港交所证券名单](https://www.hkex.com.hk/services/trading/securities/securities-lists?sc_lang=en)

每行保留柜台代码、原币 `currency`、ISIN、`providerTimestamp`、上市日、交易状态和未复权量价。`hasTrade` 要求指定日期、未停牌及量额均为正。旧日期行留在截面，行情字段留空。Futu 静态资料确认首日挂牌时，来源基准价不作昨收，`previousClose` 和 `pctChange` 均留空。上市日未知时保留空日期，并使用富途提供的正昨收。金额保留原币，`eligibleByField.amount` 仅计港元柜台。换手率和分母以十进制字符串返回，股票用 `outstanding_shares`，ETF 用 `trust_outstanding_units`。缺正分母时换手率留空。ETF 份额日期依源数据可见性，12 月 7 日样本仅对 `02800.HK` 核实为上一交易日份额。`source` 包含采集起止时间及实际批数，无法确定的 `publishedAt` 留空。[12 月 7 日对账](../../../thesis-ledger/docs/evidence/2026-12-08-market-overview-m1-hk.md)

## 港股盘中截面

`POST /api/v1/thesis-ledger/market/hk-intraday-snapshot` 使用 Data Token，输入当前香港交易日 `tradeDate` 与股票、ETF 两类 `directorySymbols`。富途在同一 OpenD 连接上按最多 400 个柜台交错采集双池，并在采集前后确认同一连续竞价状态。响应包含统一采集起止、两类各批次返回时刻、逐柜台行情时刻及港交所参考名单日期、币种、ISIN 和分类覆盖。盘中保留来源原生换手字段及原币成交额，供调用方按榜单口径投影。

## 美股收盘截面

`POST /api/v1/thesis-ledger/market/us-close-snapshot` 使用现行 Data Token，接受纽约交易日 `tradeDate`、`assetType`（`STOCK` 或 `ETF`）和可选的对应类型本地 `directorySymbols`。基于 XNYS 日历核对常规交易时段和提前收盘。富途股票与 ETF 静态目录用来对账，每次读一个证券类型，按每批最多 400 个代码请求最新快照并共享现有 OpenD 额度。盘前、盘后、夜盘行情使用富途独立时段字段，收盘截面只采用常规时段字段。旧日行保留来源时间和状态，行情字段留空。最新快照已越过请求日期或没有指定日有效成交时返回 `window_unavailable`。[富途快照字段](https://openapi.futunn.com/futu-api-doc/quote/get-market-snapshot.html)

`coverage.scope: "nasdaq_trader_reference"` 表示按取得的 Nasdaq Trader 美国挂牌名单对账。保留两份清单的生成时间。股票使用带明确类型提示的普通股和存托凭证等挂牌，ETF 从挂牌标记排除能识别的 ETN 和结构化凭证。不能确认的挂牌名称和非 ETF 产品随相应请求返回。富途类型冲突、来源目录缺项、批量快照少返和本地目录缺项分别记录。来源类型与参考分类相符的代码才作为榜单输入。本地目录用于识别详情覆盖，目录缺项的合格行情仍返回。未提交本地目录时，本地覆盖字段留空。[Nasdaq Trader 目录字段](https://nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs)

`items` 使用美国挂牌代码，保留富途源代码、挂牌市场、上市日、来源时间、交易状态、当日未复权量价、有效涨跌及换手率。价格与成交额为 USD，成交量为股票股数或 ETF 份数，两个比率均以百分数的十进制字符串表示。首日挂牌的昨收和涨跌幅留空。股票换手率采用富途流通股，ETF 采用其基金份额。缺有效分母或 ETF 返回 1 份占位值时，换手率和可用分母留空，并返回对应原因。份额有效日与上游发布时间缺信息时保持未知。`source` 保留采集起止时间和实际批数。

## 美股盘中截面

`POST /api/v1/thesis-ledger/market/us-intraday-snapshot` 使用现行 Data Token。输入当前纽约交易日 `tradeDate`，以及 `directorySymbols` 下分别去重的 `STOCK`、`ETF` 美国挂牌代码。服务先按 XNYS 日历校验常规交易会话，按富途账号的美股实时行情权限准入，再通过一条 OpenD 连接交错读取两池。每批最多 400 个代码，按候选规模预留已有快照请求额度。休市、盘前、盘后、旧交易日请求返回 422。权限未验证、采集跨出常规会话或有一池未返回数据时，响应保留来源错误。

响应含纽约会话的 `openAt` 和 `closeAt`。统一 `source` 保留采集起止、权限级别及每池 `batchTimes`，每批带请求数和回包数。各池保留挂牌参考、源目录和分类差异、旧日报价及本地目录缺口。`lastPrice` 是盘中价，成交额用富途 `turnover` 的 USD 原值，成交量为股数或基金份数。每行保留行情时间 `providerTimestamp` 以及所属批次的 `batchObservedAt`。首日无昨收时涨跌幅留空。旧日行情保留时点和状态，盘中量价留空。

股票换手采用富途流通股本口径。ETF 盘中换手率和分母均留空，保留缺份额、占位份额或有效日未确认的原因。盘中读取独立于股票和 ETF 的收盘四榜。

## 沪深盘中截面

`POST /api/v1/thesis-ledger/market/intraday-snapshot` 接收 `assetType`。股票按来源总数分页，每页最多 3,000 条。ETF 另传去重后的 `symbols`，每批最多 100 个完整沪深代码，允许上游少返。调用与同花顺单标快照共享凭据及动态预算。

响应包含 `contractVersion`、`assetType`、采集的 `startedAt`、`observedAt` 和上游的 `sourceTimestamps`。`items` 逐证券保留代码与原生现价、前收、累计成交额（元）、涨跌幅（百分数），数值以十进制字符串表示，缺值为 `null`。Server 用共享交易日历确认当前会话，并按其正式目录判断覆盖及生成三榜。

沪深同花顺盘中截面附带原始成交量。场内 ETF 有原生换手率时返回百分数值。富途 `GET /api/v1/thesis-ledger/market/cn-stock-turnover` 接受当日 `tradeDate`，沪深连续竞价时分页读取同一股票板块快照。按沪深有效正股、当日量额与流通股本筛选，返回原生换手率、逐柜台时刻、采集起止和来源覆盖。

`GET /api/v1/thesis-ledger/market/cn-close-limit-pools` 接受已收盘的 `tradeDate`，使用同花顺指定日期的涨停和跌停逐股池，读取完整分页，返回沪深股票代码、各页时间及观测时间。按来源证据处理空池和分页失败。

## 多窗口完整行情

`GET /api/v1/thesis-ledger/capabilities` 的 `multiWindowProtocols` 声明 `market-multi-window-content-v1`。该字段表示响应协议支持，不授予任何来源权限；消费者收到多窗口响应时必须同时确认 dsa-data-v1 和该协议，缺少声明或不认识协议时拒绝解析为完整行情。

当前多窗口调度用于固定 `hithink / fund-market-historical` 目标的 ETF、qfq、1d 请求。超出单窗五个日历年时，先基于已核验的交易日历规划全部子窗口，相邻窗口必须有上市后真实交易日交集。每窗最多五年，最多八次请求，共享 4.5 秒总预算；每窗重新经过生产运行时的策略、目标和准入检查。子窗失败、无覆盖、交集价格冲突或超时即停止，不以部分数据构造成功响应。

父响应保留完整 `windowObservations`，每项包含带时区的 `startedAt`、`completedAt` 和严格单窗口 `response`，禁止递归嵌套。子响应观测时间不得晚于采集完成时间；父观测时间取最晚子完成时间。重叠行情的 OHLC、量额和收盘状态必须一致，可用时间取较晚值。父响应 Bars 必须等于子窗口去重并集，完整交易日覆盖另行校验。

父价格基准保留 `request-window` 作用域与 `local-observation` 修订，不把交集一致解释为已知上游算法或全局基准。`inputFingerprint` 和价格基准修订的 `contentHash` 均使用跨语言协议 `market-multi-window-content-v1`：覆盖全部子响应和观测时间，排除传输请求 ID 与父哈希自引用。消费者必须验证完整内容指纹，不能删除子观测后按旧单窗协议接受。

Server 冻结及 Snapshot 消费端保留完整观测并离线校验；接口能力与本地合同测试不替代真实来源、数据库冻结及回测联通验收。旧单窗口仍使用原响应格式，图表读取维持下节的独立契约。

## 图表交互读取

`POST /api/v1/thesis-ledger/market/chart-bars` 使用与行情契约一致的 Bearer Token，当前支持已配置且符合对应能力条件的中国市场日线精确路由。请求除日期窗口、证券和 RouteKey 外，还须携带 `purpose: "interactive-chart"` 和固定 `routeTarget`（来源、上游、顺序）。每次请求经过运行时有效策略、必要凭据及能力检查，只调用固定目标；基础价格不检查人工窗口准入。

响应保留来源价格事实、实际来源和逐条收盘状态，`availableAt` 为真实观测时间；可返回盘中未收盘日线。实际覆盖边界和最近完整交易日从本次返回的数据计算。该端点没有 `coverageProof`，不得用作完整回测窗口或历史可见性证明；回测使用 `POST /api/v1/thesis-ledger/market/bars` 的严格完整窗口校验。上游、输入或口径失败返回安全的错误信封，不泄漏原始响应。目标运行态及真实来源验证独立执行，本地夹具不代表准入已完成。

同一端点支持已接入的中港美股票及 ETF 原生分钟路由。Server 对筛选请求附带 `screeningAsOf`，取带时区的判断时点。DSA 在读取前后核对当前路由和来源资格，从专库选出当时已收线、行情及价格口径均已可见的版本，返回实际覆盖区间与来源。逐根 `availableAt` 保留该版本的首次可见时刻，窗口 `sourcePriceBasis.observedAt` 保留所用口径中最晚的观察时刻。当前成员和固定参考证券使用同一合同。[M1 验收](../../../thesis-ledger/docs/evidence/2026-12-01-screening-minute-data-m1.md)

启用专库时，空窗口返回 `422 insufficient_coverage`，部分覆盖返回已有收线，Server 按交易日历和指标预热要求判断。DSA 无法连接专库时返回 503，目标不具备读取资格时返回 403。未配置专库的部署对该字段返回 `501 unsupported_capability`，仅按时点读取的旧调用可沿用既有行情入口，要求富途补缺的调用保留此错误。普通交互图表继续按原 60 秒缓存规则读取。[分钟行情规格](../../../thesis-ledger/docs/specs/2026-12-01-screening-minute-data.md)

## 筛选跟踪的分钟订阅

Worker 使用独立 Control Token 调用 `PUT /api/v1/thesis-ledger/control/minute-subscriptions`。`symbols` 携带港股订阅与沪深股票轮询需求，空数组撤销全部需求。Worker 从已启用的指定名单和自选跟踪中取当前版本条件实际引用的 5 分钟实际价来源，解析当前标的和固定绑定后去重。DSA 重启后由下一次 Worker 轮询恢复需求。[Worker 需求汇总](../../../thesis-ledger/apps/server/src/screening/screening-minute-subscriptions.ts)

港股采集使用已启用的分钟专库及生效的富途主路由，核对当前 OpenD 账户、连接、港股实时权限和剩余额度。SDK 回调只报告哪些标签发生更新，实际收线从该连接显式按 `K_5M / AuType.NONE` 读取。按港股交易日历核对收线后写入专库，等值重推沿用首次观察，更正保留新的可见时刻。反订阅仅针对 DSA 自己的连接，上游暂缓释放时下一轮重试。[订阅与反订阅](https://openapi.futunn.com/futu-api-doc/quote/sub.html) · [实时 K 线](https://openapi.futunn.com/futu-api-doc/quote/get-kl.html)

沪深股票使用腾讯主路由时，DSA 核实精确路由资格，按交易日历采集五分钟未复权行情。同一证券的两次上游读取至少间隔 15 秒，各跟踪共享返回窗口。对带 `screeningAsOf` 的腾讯图表请求，专库只返回判断时点已确认的收线，逐根 `availableAt` 对应连续两次相同开高低收的确认时刻。[沪深双股后台回执](../../../thesis-ledger/docs/evidence/2026-12-04-screening-tencent-worker.md)

同一路径的 `GET` 返回港股订阅所需证券 `requested`、已确认供给的 `active`、采集状态及本次 DSA 进程的累计计数。可分别核对建立订阅、反订阅、未复权读取调用和专库实际新增观察。配置及路由缺项、额度不足和上游稍后才允许退订时可读到对应状态。专库未启用时 `enabled` 为假。[M2 隔离验收](../../../thesis-ledger/docs/evidence/2026-12-01-screening-minute-data-m2.md)

## 筛选窗口的历史补缺

分钟图表请求可随 `screeningAsOf` 传入 `screeningHistory`。其中 `firstClose`、`lastClose` 为带时区的收线闭区间，`useConfiguredBudget` 表示是否启用小名单配置的新增证券预算。富途历史补缺支持港股及沪深股票原生 5 分钟未复权行情。港股使用港股日历，沪深股票使用 A 股日历，按证券后缀分别写入 XSHG、XSHE。DSA 根据交易日历计算应有收线，扣除专库最新已到达的记录，在补缺锁内复查缺段。回包仍按原判断时点过滤，后到的预热行情可供后续判断使用。

每段历史首页在同一 OpenD 连接核对 `get_history_kl_quota(get_detail=True)`。已占证券允许在余额为零时继续补取。小名单默认新增预算 `DSA_MINUTE_HISTORY_NEW_SYMBOL_BUDGET=0`，正数限制该账户滚动 168 小时内由筛选新增的不同证券数。申请新证券时先持久预留名额，上游结果不明时保留预留。接口限频触发 30 秒共享退避，完整专库窗口在退避期间仍可读。全市场对所有分钟来源关闭新增预算，混合规则的富途日线引用发送 `existingHistoryOnly: true`，沿用交互缓存，缓存缺失时只请求当前已占证券。[M3 回执](../../../thesis-ledger/docs/evidence/2026-12-01-screening-minute-data-m3.md)

## 基金净值当前路由

`GET /api/v1/thesis-ledger/market/fund-nav?symbol=000001.OF` 和 `GET /api/v1/thesis-ledger/market/fund-nav/history?symbol=000001.OF&start=...&end=...&limit=365` 使用 Data Bearer Token。最新点和历史点均返回 `version: 1`、规范化 `.OF` 代码、单位净值、净值日期、Provider、抓取时刻与 freshness。历史按净值日期严格升序。Server 直接校验上游版本和代码，并使用独立缓存键，旧缓存不作为当前响应读取。

## 报价与筹码当前路由

`GET /api/v1/thesis-ledger/market/quote?symbol=600519.SH` 与 `GET /api/v1/thesis-ledger/market/chip?symbol=600519.SH` 使用 Data Bearer Token，响应均为 `version: 1`。报价继续保留实际 Provider、上游来源、来源时间、抓取时间及单位字段；筹码仅在来源提供完整分布时返回 buckets。Server 按当前 Schema 校验原始响应并隔离旧缓存。

`GET /api/v1/thesis-ledger/market/trading-observation?symbol=510300.SH&assetType=ETF` 使用同一 Data Token，按当前北京时间返回证券、资产类型、日期、观察时刻、`normal / suspended / unknown` 及来源分页摘要。它受总开关及对应市场／资产的实时行情功能开关控制，读取期间策略修订、开关、路由或来源资格变化拒绝发布；每次重新生成的 `appliedAt` 不参与控制一致性比较。不修改行情来源或路由。CN 股票读取东方财富完整当日停牌列表，SH ETF 读取上交所基金停复牌查询并复用既有分页、交易停牌区间解析；申赎暂停不解释为交易停牌。SZ ETF 复用已启用富途的当前快照，仅消费停牌与证券状态；经原隔离 worker 有界读取，来源关闭、缺凭据、配置变化及未知字段保持 `unknown`，不改变现有报价路由。失败、截断、未知区间继续保持 `unknown`。该当前观察不能回填历史，HK／US 状态继续由同次富途快照提供。

## 基金持仓与汇率当前路由

`GET /api/v1/thesis-ledger/market/fund-holdings?symbol=000001.OF` 和 `GET /api/v1/thesis-ledger/market/fx-rates?baseCurrency=CNY&currencies=CNY,HKD` 使用 Data Bearer Token，响应使用 `version: 1`。基金持仓继续携带报告期、披露日期、Provider 与披露证据；汇率保留每条币种、日期、来源、时效及可用性。Server 不补写基金持仓版本或代码，按当前 Schema 校验，并隔离旧持仓缓存。

汇率的 `asOf` 是查询日期上界。新读取的 Yahoo 汇率以实际采纳的有效日线日期写入 `rateDate` 和缓存，`fetchedAt` 保存带时区的获取时刻，命中缓存时返回同一时刻。来源尚无所查日期的日线时，按已有七日缓存边界返回上一笔可用数据及其真实日期和陈旧标记。旧缓存按其原始记录继续读取。

汇率端点可指定 `source=ecb` 读取后台风险估值所用的欧洲央行参考汇率。请求指定 `asOf`、人民币基准以及 `CNY,HKD,USD` 三个币种。一次读取七日范围内最新且三币种齐全的同日欧元参考值，保存原值、来源地址和实际资料日到 `sourceEvidence`，由本端以欧元基准交叉折算。该路径复用 `version: 1`，结果按实际取数时刻标记 `fetchedAt`，供 Server 保存到独立的后台汇率观察。通用汇率读取继续使用现有来源和缓存。

## 衍生品合约参考

`GET /api/v1/thesis-ledger/market/derivative-contract-reference` 使用 Data Token。参数 `exchange` 可选 `CZCE`、`SHFE`、`INE`、`CFFEX`、`GFEX`、`DCE`、`SSE` 或 `SZSE`。郑商所、上期所、上期能源和中金所读取明确的 `tradingDay`，广期所、大商所合约及沪深期权读取来源当前表。上期所返回的合并表使用上期能源同日原表核对，通过 `supportingSourceUrls` 标明辅助来源。

`DCE` 通过已启用的同花顺标的代码表一次读取当前挂牌期货。凭据缺失、账号停用、单次回包未覆盖完整目录或代码重复时返回具体原因。返回中用 `sourceObservedAt` 保存同花顺数据时间，`sourceDay` 留空，`fetchedAt` 保存实际获取时间。月均价期货保留 `F` 后缀及供应商完整代码，合约月按代码和前月交割日期共同核对。连续／主连／指数序列由各自的来源核对承接。

`kind=option` 支持通过同花顺采集 `DCE`、`CZCE`、`SHFE` 和 `INE` 的当前商品期权。分页结束后校验全市场代码无重复。若各页报告的数据时间不同，重新取一次完整代码表，对照全市场代码顺序和目标交易所记录的所有原始字段。两轮不同则返回 `snapshot_changed`。各页不同的数据时间保存在 `sourcePageObservedAt`，`sourceObservedAt` 保存其中最晚时点。期权标的以同花顺挂牌期货核对，保留常规及 `MS` 系列代码、认购／认沽、行权价、标的合约月及期权到期日。郑商所根据标的最后交割日期核对四位查询码，另存三位交易码及供应商完整代码。逐合约明细才提供的合约单位留空。

六家期货交易所支持 `kind=continuous`，读取已启用的同花顺主连表、主力表和合约基础表。用交易所与完整主连代码核对同一来源记录中的品种，再按交易所与品种核对主力表给出的具体合约。缺少主力时保留空值。响应分别保存主连完整代码、来源短代码、主力完整代码和适用的查询代码。`sourceObservedAt` 保存主力表时间，`sourcePageObservedAt` 保留本次采用的来源时间。`sourceDay` 及主连行的 `contractMonth` 留空。

响应保留来源、资料日期和实际取数时间。深交所的资料日期可以是即将开始的交易日，上交所当日合约表的日期留空时保留未知。每条合约分别提供来源原码和查询代码。期权另提供交易代码、标的、合约月、认购或认沽、到期日及来源可用的行权价和合约单位。郑商所的交割年月来自官方参考表，四位查询码可由该字段与原始三位代码交叉核对。

中金所使用交易参数静态原表 `http://www.cffex.com.cn/sj/jycs/YYYYMM/DD/index.xml`，校验表中交易日与请求一致。期货与股指期权共同返回，逐行通过 `kind` 区分。股指期权保留带连字符的原始交易代码、标的指数、行权价和权利方向，期货及期权保留原表合约月、上市日与最后交易日。此目录可供查询，行情接口的股指期权覆盖另行验收。

广期所通过公开的合约信息入口读取期货和商品期权两张当前表。原表无明确资料日期，`sourceDay` 留空。期货合约月由最后交割日和原始代码核对，商品期权以同一批期货合约识别标的及合约月，最后交易日另存。期权可能于标的合约月之前到期。接口保留来源原码，查询码转为大写。

## 当前 Data 能力与 Control 路由

`GET /api/v1/thesis-ledger/capabilities` 只声明 `dataContract: "dsa-data-v1"`、`serviceCapabilities.fundNav: true` 和多窗口协议。`fundNav` 表示净值端点已安装，不表示某只基金的真实 Provider 当前可用；实际来源须由请求响应核验。Server 健康检查读取此端点。

Provider registry 当前通过 `GET /api/v1/thesis-ledger/control/providers` 返回；配置、只读测试、移除分别使用 `/api/v1/thesis-ledger/control/providers/{providerId}/config`、`/test`、`/remove`。这些路由使用独立 Control Token 与 `contractVersion: 1`。凭证只接受结构化 `credentials`，旧 `credential` 单字符串及旧版本信封在修改状态前被拒绝。Longbridge OAuth 会话使用 `/api/v1/thesis-ledger/control/providers/longbridge/oauth/sessions`，创建请求使用当前 Control 信封；当前会话、按 ID 查询和取消仍使用同一路径前缀。

Registry、配置、测试、移除及 OAuth 成功响应均携带 `contractVersion: 1` 和 `consumer: "thesis-ledger"`。配置、测试与移除响应回传 `requestId` 和 `providerId`；Server 校验版本、consumer、请求身份和 Provider 身份后再消费，移除的 tombstone 必须属于同一 Provider。OAuth 查询和取消响应必须属于请求的会话；取消请求体使用当前 Control 信封，旧版本不会更改会话状态。Server 对桌面继续提供既有公开会话结构，不透传令牌。

```text
POST /api/v1/thesis-ledger/control/handshake
POST /api/v1/thesis-ledger/control/policies/apply
GET /api/v1/thesis-ledger/control/policies/effective
GET /api/v1/thesis-ledger/control/routes/capabilities?contractVersion=1
GET /api/v1/thesis-ledger/catalog/snapshot
GET /api/v1/thesis-ledger/catalog/delta?cursor=generation:1
POST /api/v1/thesis-ledger/control/catalog/jobs
GET /api/v1/thesis-ledger/control/catalog/jobs/{jobId}
POST /api/v1/thesis-ledger/control/catalog/ack
```

请求必须携带：

```text
Authorization: Bearer ${THESIS_LEDGER_DSA_TOKEN}
```

Control 路由必须使用独立的控制凭证，不能复用 Data Contract Token：

```text
Authorization: Bearer ${THESIS_LEDGER_CONTROL_TOKEN}
```

浏览器和客户端只访问 ThesisLedger facade；Control Token 只存在于 ThesisLedger 服务端到 DSA 的请求链路。

生效策略读取默认使用 dsa-control-v1；错误合同返回 `CONTROL_CONTRACT_UNSUPPORTED`。

## 当前 Control 策略与 Provider

- Control 与 Data 分别使用独立 Token；当前 Control 请求固定 `contractVersion: 1`、`consumer: "thesis-ledger"`，路由按 `RouteKey` 与 `providerId / upstreamSource` 精确匹配。
- Provider registry 声明各来源的真实能力。`REALTIME_QUOTE`、`DAILY_BAR`、`FUND_NAV`、`FUND_NAV_HISTORY` 和 `CHIP_SUMMARY` 只有在对应适配器、来源修订与准入证据有效时才成为可执行目标；有序目标上限为 2。
- Provider 凭证写入 DSA 控制库的加密字段；响应只返回 `configured`、`credentialConfigured`、健康和能力状态，不回显凭证。空凭证保存表示保留旧值，显式 `clearCredentials` 才会清除。
- RQData 注册为 `rqdata`，通过既有 `/control/providers/rqdata/config` 保存 `credentials: { method: "username_password", values: { username, password } }`；首次保存要求两个字段完整，后续省略或空字段保留已有值，密码有效内容不去除首尾空格。单字符串 `credential` 拒绝。账号快照来自加密 Control 配置，不读取隐式环境账号；清除或删除 Provider 后快照无账号值。公共 registry 仅给出字段是否配置，配置成功不验证接口权限；当前可路由能力为空，不能据此请求行情或事件。账号修订绑定凭据来源与主密钥，读取前后轮换会拒绝晚到结果。
- Provider test 是只读、逐 Capability 的有界 smoke：fixture 模式调用确定性 fixture，非 fixture 模式调用对应 Provider 适配器，并写入 scoped health；只返回每项状态和稳定错误码，不返回原始异常或临时凭证。
- Policy Apply 要求单调递增 `revision`。同一 revision 的相同请求幂等，内容冲突或旧 revision 拒绝；DSA 先原子写入 Desired/Effective projection，再按当前配置和实际单标适配能力计算每条路由的 eligible Provider。Desired Policy/Provider manifest 记录用户期望能力；Effective Policy 必须反映当前可执行能力，不能把不安全的全市场函数伪装成单标能力。
- Provider fallback 只在同一 capability 的有序候选内发生。Quote/NAV 是 record-level，Bars/NAV history 是 sequence-level，`CHIP_SUMMARY` 是摘要级；响应保留实际 `provider` 和 `fallbackUsed`，不使用 `provider=CACHE`。Indicator 只能继承统一 gateway 的 `DAILY_BAR` 输入来源，不调用 DSA native `DataFetcherManager`。
- Catalog 通过完整快照或带 cursor 的 delta 传输，使用 `generation`、`checksum`、`cursor` 和持久化 ACK。ThesisLedger 只有校验完整快照，或原子应用 delta 并重算完整 checksum 后，才切换本地目录状态；cursor 过期时回退到完整快照。
- Catalog trigger 只创建或复用 `pending`/`running` Job 并快速返回；Provider 抓取由 DSA worker 异步执行。调用方通过受 Control Token 保护的 Job status 查询观察 `pending`、`running`、`succeeded`、`failed` 和 `timeout`，只有 `succeeded` 才允许 ACK 新 generation。
- Catalog Job 响应包含 `contractVersion: 1`、`consumer: thesis-ledger`；触发响应回传本次 `requestId`，轮询绑定路径中的 Job ID。ACK 必须携带非空请求身份、正整数 generation 和 SHA-256 checksum，响应回传同一信封、身份、checksum 与 cursor。ACK 的当前目录核验与写入在同一数据库写事务中完成，迟到的旧 generation 返回 409。Snapshot/Delta 读取重算持久化目录摘要并验证条目唯一及游标身份；现行游标为 `generation:<正整数>`，`0`、`generation:0` 和未知游标返回 409，初次同步直接读取无 cursor 的完整快照。

## 运行时与持久化边界

- DSA 原生分析继续使用既有 Provider 配置和 fallback；ThesisLedger consumer 只使用 Control Contract 的 Effective Policy，不读取原生默认优先级。
- DSA 拥有策略、来源配置、精确路由准入、来源健康和目录代次。开发环境切换时将这些记录迁入 DSA 专用 PostgreSQL。旧请求预算表随停写备份保留。各表的读取入口和处置见[存储迁移规格](../specs/2026-12-01-dsa-postgresql-storage.md)。
- ThesisLedger PostgreSQL 保存 Desired Policy、目录 Instrument、Asset 关联和产品缓存；Desktop 的 `/market-data` 是完整配置入口，Mobile 不提供配置或写入入口。

## 能力边界

当前回测的 Calendar 与 Instrument Facts 通过 `GET /api/v1/thesis-ledger/backtest/calendar`、`GET /api/v1/thesis-ledger/backtest/instrument-facts` 读取，响应 `version: 1`，继续按请求窗口与 `dataAsOf` 校验来源覆盖和知识时间。公司行动由 事件接口供当前 Snapshot 冻结。独立业务路由统一位于 `/api/v1/thesis-ledger`。

`instrument-facts` 的真实来源读取接受成组的 `barAdjustment`、`barProviderId`、`barUpstreamSource`、`barRouteIndex` 查询参数；DSA 将其与请求的 `market`、`instrumentType` 组成精确日线 RouteKey 和 RouteTarget，经当前 dsa-data-v1 准入路由读取。参数只给出部分时返回 422；未提供精确路由时历史可交易性保持 `unavailable`，不会自行改用 `none` 口径或其他来源。已核验 HiThink ETF 成功响应中的缺 Bar 日按下述日级规则分类。

HiThink ETF 来源适配器的显式 `allow_missing_sessions=True` 内部解析入口已接入 `instrument-facts` 的可交易性读取：成功且分页已核实的响应同时返回有效 Bar、缺失日期和原响应字节摘要。默认价格调用继续要求完整 Bar 窗口。

CN 日线行情请求可显式设置 `tradabilityMode: "assume-untradable-no-bar"`。成功响应同时返回实际 Bar 与 `historicalTradabilityWindows`：单窗一条，多窗按原来源窗口排列，每条保持自己的原响应 SHA-256、真实采集时间、分页完成证明和完整预期交易日状态分区。父窗口的状态并集必须覆盖独立日历，重叠日期状态一致，已观测交易日与实际 Bar 一一对应；来源窗口间的价格交集兼容性仍须成立。普通行情请求维持严格完整 Bar 校验。异常、零量、来源失败或未确认分页不作为缺日成功。

`instrument-facts` 的 `identityOnly=true` 只返回静态身份、交易单位等事实，不再次读取行情；`fact.tradable=false`，无日级证据。Server 将该原始响应独立冻结，并以同次执行行情的来源窗口证据组成回测依赖。当前采集的缺日假设只用于固定来源回测，不能据此建立历史 PIT 可用性。

真实生产响应的 `historicalTradability` 字段使用日级证据合同，绑定已上市范围、独立日历/上市来源、精确行情路由和来源修订、响应 SHA-256 及真实采集时间。正成交量完整 Bar 日期为 `observed-traded`，缺 Bar 日期为 `assumed-untradable-no-bar`；来源失败、异常/零量 Bar、证据不完整或晚于 `dataAsOf` 时不可用。`coverage.complete` 表示预期交易日均有状态；`fact.tradable` 仅表示窗口内存在已观测交易日，不能作为全部日期可交易的证明。全部日期缺 Bar 的已核验成功响应仍可提供完整状态。

日线价格研究可在 `tradabilityMode="assume-untradable-no-bar"` 时使用 `dailyObservationContract="market-daily-tradability-window-v1"`。窗口证据以 `priceOnlyAllowed` 记录该配置。启用时，有效正 OHLC 且成交量未知记为 `observed-price-only`，正量记为 `observed-traded`。缺日、真实零量、负量、错误 OHLC 和 Yahoo 特定来源的零量规则沿用原业务约束。消费者同时核对合同名、请求配置和证据字段。

`observed-price-only`表示价格观察，不授予真实份额执行或历史PIT资格。身份响应及冻结事实中的真实`tradable`断言仍只依据已交易观察；Server仅在明确采用版本2的归一化价格研究中消费价格观察，量能指标和参与率仍依赖实际有效量。跨仓消费者、冻结和重放验收由ThesisLedger的[整改任务](../../../thesis-ledger/docs/archive/tasks/2026-11-20-backtest-practical-design.md)持有。

首个生产者是已准入 HiThink ETF 日线；其他未提供完整证据元数据的来源保持不可用。上市事实使用已有独立来源的 `knownAt`，本地日历保守使用本次采集时间作为 `availableAt`；真实采集时间只建立当前快照证据，不核发历史决策 PIT 资格。Server 的新字段核验、Snapshot 冻结和 Runner 日级消费由后续阶段承担。

- ETF 单标报价只能使用已确认的单标适配器：efinance 使用 `get_quote_snapshot(symbol)`；当前 AkShare ETF 全市场接口不属于可执行目标，单标失败保持 unavailable，不回退全市场。新增 ETF 来源必须先声明并验证单标适配器。
- Fund NAV 接受 `.OF` 场外基金代码，返回单位净值、净值日期、Provider 和 delayed/stale/unavailable freshness；先校验上游完整序列，再按当前请求选最新点或历史窗口，实际返回行须落在来源准入范围内。该净值只作为估值输入，不作为截图审核结果。
- Fund holdings 保留报告期与原始百分比转换后的权重，不归一放大；未知真实披露时间返回 `disclosureDate: null`，不得用 `fetchedAt` 推定公告可见时间。持仓行异常拒绝，合法响应也不自动证明披露完整性。
- Bars 当前路由只支持 `1d`；`1m` 返回 `unsupported_capability`。
- 指标支持 MA、MACD、RSI；ATR 返回 `unsupported_capability`。
- Chip 通过显式 `CHIP_SUMMARY` 当前策略路由，至少返回摘要字段；没有可靠完整分布时省略 `buckets` 和 `mainPeak`，不使用估算值填充。未由 manifest 声明的 Provider/InstrumentType 组合在 Policy apply 时原子拒绝。
- `THESIS_LEDGER_FIXTURE_MODE=true` 时使用固定 fixture，供 CI 和集成门禁显式开启；默认值为 `false`，生产必须保持关闭，避免 fixture 结果被误当成 Effective Policy/真实 Provider 验收。

## 错误

错误响应的 `detail` 包含 `contractVersion`、稳定 `code`、`message`、`requestId` 和 `diagnosticId`。Data Contract 常见 code 为 `unauthorized`、`service_misconfigured`、`unsupported_capability`、`upstream_unavailable` 和 `upstream_invalid_response`；Control Contract 另有 `INVALID_CONSUMER`、`UNKNOWN_PROVIDER`、`STALE_REVISION`、`NO_ELIGIBLE_PROVIDER`、`CATALOG_CURSOR_EXPIRED`、`catalog_provider_timeout`、`catalog_provider_unavailable` 和 `catalog_all_providers_unavailable`。
