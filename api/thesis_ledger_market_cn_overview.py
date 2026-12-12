"""行情总览的沪深股票换手、涨跌停池与概念成分来源。"""

from datetime import date, datetime, time
import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
import requests

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from data_provider.futu_cn_turnover import CN_ZONE
from data_provider.futu_market import FutuMarketAdapter, FutuMarketError
from data_provider.security_lot_size import LotSizeError
from src.services.thesis_ledger_hithink_quote import HiThinkQuoteError, HiThinkSnapshotAdapter
from src.services.thesis_ledger_probe_store import ReadOnlyProbeStore

router = APIRouter(dependencies=[Depends(require_contract_token)])
CN_SYMBOL = re.compile(r"^[0-9]{6}\.(SH|SZ|BJ)$")


def _credential(store, provider_id):
    credential = store.provider_credential_snapshot(provider_id)
    provider = next((entry for entry in store.provider_registry() if entry["providerId"] == provider_id), None)
    if not provider or not provider["enabled"] or provider["configVersion"] != credential.config_version or not credential.values:
        _error("not_configured", "行情来源未启用或凭据不可用", 503)
    return credential


def _stable_response(store, provider_id, credential, response, data):
    if _credential(store, provider_id) != credential:
        _error("configuration_changed", "行情来源配置在取数期间变更", 503)
    response.headers["Cache-Control"] = "no-store"
    return {"contractVersion": CONTRACT_VERSION, **data}


@router.get("/market/cn-stock-turnover")
def cn_stock_turnover(tradeDate: date, response: Response):
    if tradeDate != datetime.now(CN_ZONE).date():
        _error("invalid_request", "富途沪深盘中换手仅支持当日", 422)
    store = ReadOnlyProbeStore()
    credential = _credential(store, "futu")
    try:
        snapshot = FutuMarketAdapter(**credential.values).get_cn_intraday_turnover(tradeDate)
    except (FutuMarketError, LotSizeError) as error:
        _error(error.code, str(error), 503)
    return _stable_response(store, "futu", credential, response, snapshot)


def read_hithink_limit_pool(fetch, dataset, day):
    date_ms = int(datetime.combine(day, time.min, CN_ZONE).timestamp()) * 1000
    size = 200
    symbols = set()
    total = None
    timestamps = []
    for page in range(1, 31):
        data = fetch(dataset, {"date_ms": date_ms, "page": page, "size": size}, 4.0)
        items, paging, stamp = data.get("item"), data.get("pagination"), data.get("timestamp")
        if not isinstance(items, list) or not isinstance(paging, dict) or type(stamp) is not int or stamp <= 0:
            raise HiThinkQuoteError("invalid_response", "同花顺涨跌停池缺少数据或时间")
        if total is None:
            total = paging.get("total")
        if type(total) is not int or not 0 <= total <= 6000 or paging.get("total") != total or paging.get("page") != page:
            raise HiThinkQuoteError("invalid_response", "同花顺涨跌停池分页总数不一致")
        if len(items) != max(0, min(size, total - (page - 1) * size)):
            raise HiThinkQuoteError("insufficient_coverage", "同花顺涨跌停池分页不完整")
        timestamps.append(stamp)
        for row in items:
            code = row.get("thscode") if isinstance(row, dict) else None
            if not isinstance(code, str) or not CN_SYMBOL.fullmatch(code) or code in symbols:
                raise HiThinkQuoteError("invalid_response", "同花顺涨跌停池证券身份缺失或重复")
            symbols.add(code)
        if len(symbols) == total:
            return {"symbols": sorted(code for code in symbols if not code.endswith(".BJ")),
                    "timestamps": timestamps}
    raise HiThinkQuoteError("insufficient_coverage", "同花顺涨跌停池超出分页范围")


@router.get("/market/cn-close-limit-pools")
def cn_close_limit_pools(tradeDate: date, response: Response):
    if tradeDate > datetime.now(CN_ZONE).date():
        _error("invalid_request", "请查询已结束的沪深交易日", 422)
    store = ReadOnlyProbeStore()
    credential = _credential(store, "hithink")
    try:
        with requests.Session() as session:
            adapter = HiThinkSnapshotAdapter(api_key=credential.values.get("apiKey"), http_get=session.get)
            up = read_hithink_limit_pool(adapter.fetch_limit_pool_page, "limit-up-pool", tradeDate)
            down = read_hithink_limit_pool(adapter.fetch_limit_pool_page, "limit-down-pool", tradeDate)
    except HiThinkQuoteError as error:
        _error(error.code, str(error), 503)
    return _stable_response(store, "hithink", credential, response, {
        "tradeDate": tradeDate.isoformat(), "providerId": "hithink", "observedAt": datetime.now(CN_ZONE).isoformat(),
        "limitUp": up, "limitDown": down,
    })


def _concept_name(catalog, code):
    rows = catalog.get("item")
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
        raise HiThinkQuoteError("invalid_response", "同花顺概念目录无效")
    names = [row.get("name") for row in rows if row.get("thscode") == code]
    if not names:
        _error("not_found", "同花顺概念目录没有该代码", 404)
    if len(names) != 1 or not isinstance(names[0], str) or not names[0].strip():
        raise HiThinkQuoteError("invalid_response", "同花顺概念身份缺失或重复")
    return names[0].strip()


def _concept_members(data):
    rows = data.get("item")
    timestamp = data.get("timestamp")
    if not isinstance(rows, list) or len(rows) > 12000 or type(timestamp) is not int or timestamp <= 0:
        raise HiThinkQuoteError("invalid_response", "同花顺概念成分或数据时间无效")
    try:
        source_timestamp = datetime.fromtimestamp(timestamp / 1000, tz=CN_ZONE).isoformat()
    except (ValueError, OverflowError, OSError):
        raise HiThinkQuoteError("invalid_response", "同花顺概念成分数据时间无效") from None
    members = {}
    for row in rows:
        symbol = row.get("thscode") if isinstance(row, dict) else None
        if not isinstance(symbol, str) or CN_SYMBOL.fullmatch(symbol) is None or symbol in members:
            raise HiThinkQuoteError("invalid_response", "同花顺概念成分证券身份无效或重复")
        name = row.get("name")
        if row.get("ticker") != symbol[:6] or not isinstance(name, str) or not name.strip():
            raise HiThinkQuoteError("invalid_response", "同花顺概念成分代码或简称不一致")
        members[symbol] = name.strip()
    return source_timestamp, [{"symbol": symbol, "name": name} for symbol, name in members.items()]


@router.get("/market/cn-concept-snapshot")
def cn_concept_snapshot(
    conceptCode: Annotated[str, Query(pattern=r"^[0-9]{6}\.TI$")], request: Request, response: Response,
):
    if request.query_params.multi_items() != [("conceptCode", conceptCode)]:
        _error("invalid_request", "同花顺概念成分只按概念代码读取当前名单", 422)
    store = ReadOnlyProbeStore()
    credential = _credential(store, "hithink")
    try:
        with requests.Session() as session:
            adapter = HiThinkSnapshotAdapter(api_key=credential.values.get("apiKey"), http_get=session.get)
            name = _concept_name(adapter.fetch_concept_catalog(), conceptCode)
            source_timestamp, members = _concept_members(adapter.fetch_concept_members(conceptCode))
    except HiThinkQuoteError as error:
        _error(error.code, str(error), 503)
    return _stable_response(store, "hithink", credential, response, {
        "concept": {"code": conceptCode, "label": name, "classification": "cn_concept"},
        "source": {"providerId": "hithink", "dataset": "ths-stock-list", "sourceTimestamp": source_timestamp,
                   "observedAt": datetime.now(CN_ZONE).isoformat(), "effectiveDate": None},
        "items": members,
    })
