"""经 Data Token 读取港股股票与 ETF 收盘截面。"""

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from data_provider.futu_hk_close_snapshot import HK_ZONE
from data_provider.futu_market import FutuMarketAdapter, FutuMarketError
from data_provider.hkex_close_reference import (
    HKEX_SECURITIES_URL, HkexReferenceError, read_hkex_intraday_references, read_hkex_reference,
)
from data_provider.security_lot_size import LotSizeError
from src.services.thesis_ledger_multimarket_calendar import multimarket_calendar_fact
from src.services.thesis_ledger_probe_store import ReadOnlyProbeStore

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = {"STOCK": Lock(), "ETF": Lock()}
HkSymbol = Annotated[str, StringConstraints(pattern=r"^[0-9]{5}\.HK$")]


class HkCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tradeDate: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    assetType: Literal["STOCK", "ETF"]
    directorySymbols: list[HkSymbol] | None = Field(default=None, max_length=10000)


def _market_close(day, now):
    if day > now.astimezone(HK_ZONE).date():
        _error("invalid_request", "只读取已经收盘的港股交易日", 422)
    fact = multimarket_calendar_fact("HK", day, day, now)
    if fact is None:
        _error("insufficient_coverage", "港股交易日历暂不可用", 503)
    trade_date = day.isoformat()
    if day.weekday() >= 5 or trade_date in fact["holidays"]:
        _error("invalid_request", "指定日期为港股休市日", 422)
    sessions = next((entry["sessions"] for entry in fact["sessionOverrides"] if entry["date"] == trade_date), fact["sessions"])
    close_at = datetime.combine(day, time.min, HK_ZONE) + timedelta(minutes=sessions[-1]["endMinute"])
    if now < close_at:
        _error("invalid_request", "指定港股交易日尚未收盘", 422)
    return close_at


def _credential(store):
    credential = store.provider_credential_snapshot("futu")
    provider = next((entry for entry in store.provider_registry() if entry["providerId"] == "futu"), None)
    if (not provider or not provider["enabled"] or provider["configVersion"] != credential.config_version
            or credential.source not in {"environment", "control"} or not credential.values):
        _error("not_configured", "富途 OpenD 未启用或凭据不可用", 503)
    return credential


def _response_data(snapshot, reference, updated_on, directory):
    listed = reference.keys() - set(snapshot["listedAfterTradeDate"])
    eligible = Counter({"pctChange": 0, "amount": 0, "turnoverRatePct": 0})
    items = []
    for quote in snapshot["items"]:
        symbol = quote["symbol"]
        identity = reference[symbol]
        local = None if directory is None else symbol in directory
        item = {**quote, **identity, "inLocalDirectory": local}
        items.append(item)
        eligible["pctChange"] += item["pctChange"] is not None
        eligible["amount"] += item["hasTrade"] and item["currency"] == "HKD"
        eligible["turnoverRatePct"] += item["turnoverRatePct"] is not None

    by_status = Counter(item["tradingStatus"] for item in items)
    return {
        "items": items,
        "coverage": {
            "scope": "hkex_reference", "reference": {"url": HKEX_SECURITIES_URL, "updatedOn": updated_on.isoformat()},
            "referenceCounters": len(listed), "sourceRows": len(items),
            "byCurrency": dict(Counter(reference[symbol]["currency"] for symbol in sorted(listed))),
            "traded": sum(item["hasTrade"] for item in items),
            "byTradingStatus": dict(by_status), "eligibleByField": dict(eligible),
            "listedAfterTradeDate": snapshot["listedAfterTradeDate"],
            "missingFromFutuCatalog": snapshot["missingFromFutuCatalog"], "missingFromSnapshot": snapshot["missingFromSnapshot"],
            "missingFromLocalDirectory": None if directory is None else sorted(listed - directory),
        },
    }


@router.post("/market/hk-close-snapshot")
def market_hk_close_snapshot(body: HkCloseRequest, response: Response):
    try:
        day = date.fromisoformat(body.tradeDate)
    except ValueError:
        _error("invalid_request", "tradeDate 必须是有效交易日期", 422)
    directory = None if body.directorySymbols is None else set(body.directorySymbols)
    if directory is not None and (len(directory) != len(body.directorySymbols) or "00000.HK" in directory):
        _error("invalid_request", "港股目录应使用去重后的有效柜台代码", 422)
    close_at = _market_close(day, datetime.now(timezone.utc))
    lock = _acquisition[body.assetType]
    if not lock.acquire(blocking=False):
        _error("upstream_unavailable", "同类型港股收盘行情正在读取", 503)
    try:
        store = ReadOnlyProbeStore()
        credential = _credential(store)
        updated_on, reference = read_hkex_reference(body.assetType)
        if updated_on < day:
            _error("insufficient_coverage", "港交所证券名单早于指定交易日", 503)
        adapter = FutuMarketAdapter(**credential.values)
        snapshot = adapter.get_hk_close_snapshot(sorted(reference), day, body.assetType)
        if _credential(store) != credential:
            _error("configuration_changed", "富途账号配置在取数期间变更", 503)
    except (FutuMarketError, LotSizeError) as error:
        _error(error.code, str(error), 503)
    except HkexReferenceError as error:
        _error("upstream_unavailable", str(error), 503)
    finally:
        lock.release()

    response.headers["Cache-Control"] = "no-store"
    return {
        "contractVersion": CONTRACT_VERSION, "market": "HK", "assetType": body.assetType,
        "tradeDate": body.tradeDate, "closeAt": close_at.isoformat(), "priceAdjustment": "unadjusted",
        "units": {"price": "counter_currency", "amount": "counter_currency", "amountRanking": "HKD",
                  "volume": "share" if body.assetType == "STOCK" else "fund_unit", "pctChange": "percent",
                  "turnoverRatePct": "percent"},
        "turnoverDenominatorField": "outstanding_shares" if body.assetType == "STOCK" else "trust_outstanding_units",
        "source": snapshot["source"], **_response_data(snapshot, reference, updated_on, directory),
    }


AssetType = Literal["STOCK", "ETF"]
_intraday_lock = Lock()
_intraday_reference = None


class HkIntradayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tradeDate: date
    directorySymbols: dict[AssetType, Annotated[list[HkSymbol], Field(max_length=10000)]]


def _cached_intraday_reference(day):
    global _intraday_reference
    now = monotonic()
    if _intraday_reference is None or _intraday_reference[0] != day or _intraday_reference[1] <= now:
        _intraday_reference = (day, now + 300, read_hkex_intraday_references())
    return _intraday_reference[2]


@router.post("/market/hk-intraday-snapshot")
def market_hk_intraday_snapshot(body: HkIntradayRequest, response: Response):
    day = body.tradeDate
    if day != datetime.now(HK_ZONE).date():
        _error("invalid_request", "港股盘中只读当前交易日期", 422)
    directories = {kind: set(codes) for kind, codes in body.directorySymbols.items()}
    if (directories.keys() != {"STOCK", "ETF"}
            or any(len(codes) != len(directories[kind]) or "00000.HK" in codes
                   for kind, codes in body.directorySymbols.items())):
        _error("invalid_request", "港股双池目录应使用去重后的有效柜台代码", 422)
    if not _intraday_lock.acquire(blocking=False):
        _error("upstream_unavailable", "港股盘中双池正在读取", 503)
    try:
        store = ReadOnlyProbeStore()
        credential = _credential(store)
        updated_on, refs = _cached_intraday_reference(day)
        adapter = FutuMarketAdapter(**credential.values)
        snapshot = adapter.get_hk_intraday_snapshot({kind: sorted(ref) for kind, ref in refs.items()}, day)
        if _credential(store) != credential:
            _error("configuration_changed", "富途账号配置在取数期间变更", 503)
    except (FutuMarketError, LotSizeError) as error:
        _error(error.code, str(error), 503)
    except HkexReferenceError as error:
        _error("upstream_unavailable", str(error), 503)
    finally:
        _intraday_lock.release()

    response.headers["Cache-Control"] = "no-store"
    source = snapshot["source"]
    return {
        "contractVersion": CONTRACT_VERSION, "market": "HK", "tradeDate": day.isoformat(), "source": source,
        "pools": {
            kind: _response_data(pool, refs[kind], updated_on, directories[kind])
            for kind, pool in snapshot["pools"].items()
        },
    }
