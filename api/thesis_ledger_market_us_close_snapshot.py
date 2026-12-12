"""经 Data Token 读取美股美元挂牌的常规盘中和收盘截面。"""

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from api.thesis_ledger_market_hk_close_snapshot import _credential
from data_provider.futu_market import FutuMarketAdapter, FutuMarketError
from data_provider.futu_us_close_snapshot import TURNOVER_FIELDS
from data_provider.futu_us_intraday_snapshot import ASSET_TYPES
from data_provider.nasdaq_close_reference import DIRECTORY_URL, US_ZONE, NasdaqReferenceError, read_nasdaq_close_reference
from data_provider.security_lot_size import LotSizeError
from src.services.thesis_ledger_multimarket_calendar import multimarket_calendar_fact
from src.services.thesis_ledger_probe_store import ReadOnlyProbeStore

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = Lock()
_intraday_reference = None
UsSymbol = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9.\- /+^]{0,31}$")]


class UsCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tradeDate: date
    assetType: Literal["STOCK", "ETF"]
    directorySymbols: list[UsSymbol] | None = Field(default=None, max_length=25000)


class UsIntradayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tradeDate: date
    directorySymbols: dict[Literal["STOCK", "ETF"], Annotated[list[UsSymbol], Field(max_length=25000)]]


def _regular_session(day, now):
    fact = multimarket_calendar_fact("US", day, day, now)
    if fact is None:
        _error("insufficient_coverage", "美股交易日历暂不可用", 503)
    if day.weekday() >= 5 or day.isoformat() in fact["holidays"]:
        _error("invalid_request", "指定日期为美股休市日", 422)
    sessions = next((entry["sessions"] for entry in fact["sessionOverrides"] if entry["date"] == day.isoformat()),
                    fact["sessions"])
    midnight = datetime.combine(day, time.min, US_ZONE)
    open_at = midnight + timedelta(minutes=sessions[0]["startMinute"])
    close_at = midnight + timedelta(minutes=sessions[-1]["endMinute"])
    return open_at, close_at


def _market_session(day, now):
    if day > now.astimezone(US_ZONE).date():
        _error("invalid_request", "只读取已经收盘的美股交易日", 422)
    open_at, close_at = _regular_session(day, now)
    if now < close_at:
        _error("invalid_request", "指定美股交易日尚未收盘", 422)
    return open_at, close_at


def _checked_reference(reference_data, day, observed_at):
    if any(at.date() < day or at > observed_at for at in reference_data["generated"].values()):
        _error("insufficient_coverage", "Nasdaq Trader 名单生成时间与指定交易日不匹配", 503)
    return reference_data


def _cached_intraday_reference(day, clock):
    global _intraday_reference
    if _intraday_reference is None or _intraday_reference[0] != day or _intraday_reference[1] <= monotonic():
        reference_data = _checked_reference(read_nasdaq_close_reference(), day, clock())
        _intraday_reference = (day, monotonic() + 300, reference_data)
    return _intraday_reference[2]


def _units(asset_type):
    return {"price": "USD", "amount": "USD", "amountRanking": "USD",
            "volume": "share" if asset_type == "STOCK" else "fund_unit",
            "pctChange": "percent", "turnoverRatePct": "percent"}


def _response_data(snapshot, reference, generated, reference_exclusions, directory):
    listed = reference.keys() - set(snapshot["listedAfterTradeDate"])
    local_coverage = None if directory is None else {
        symbol for symbol in listed if not directory.isdisjoint(reference[symbol]["aliases"])
    }
    eligible = Counter({"pctChange": 0, "amount": 0, "turnoverRatePct": 0})
    items = []
    for quote in snapshot["items"]:
        symbol = quote["symbol"]
        listing = reference[symbol]
        items.append({**quote, "name": listing["name"], "listingExchange": listing["listingExchange"],
                      "inLocalDirectory": None if local_coverage is None else symbol in local_coverage})
        eligible["pctChange"] += quote["pctChange"] is not None
        eligible["amount"] += quote["hasTrade"]
        eligible["turnoverRatePct"] += quote["turnoverRatePct"] is not None
    by_status = Counter(item["tradingStatus"] for item in items)
    return {
        "items": items,
        "coverage": {
            "scope": "nasdaq_trader_reference",
            "references": [{"url": DIRECTORY_URL + name, "generatedAt": at.isoformat()} for name, at in generated.items()],
            "referenceCounters": len(listed), "sourceRows": snapshot["sourceRows"], "traded": eligible["amount"],
            "byTradingStatus": dict(by_status), "eligibleByField": dict(eligible),
            "listedAfterTradeDate": snapshot["listedAfterTradeDate"],
            "missingFromFutuCatalog": snapshot["missingFromFutuCatalog"], "missingFromSnapshot": snapshot["missingFromSnapshot"],
            "classificationDifferences": snapshot["classificationDifferences"],
            "excludedFromReference": reference_exclusions,
            "missingFromLocalDirectory": None if local_coverage is None else sorted(listed - local_coverage),
        },
    }


@router.post("/market/us-close-snapshot")
def market_us_close_snapshot(body: UsCloseRequest, response: Response):
    directory = None if body.directorySymbols is None else set(body.directorySymbols)
    if directory is not None and len(directory) != len(body.directorySymbols):
        _error("invalid_request", "美股目录应使用去重后的挂牌代码", 422)
    now = datetime.now(timezone.utc)
    open_at, close_at = _market_session(body.tradeDate, now)
    if not _acquisition.acquire(blocking=False):
        _error("upstream_unavailable", "美股富途收盘批量行情正在读取", 503)
    try:
        store = ReadOnlyProbeStore()
        credential = _credential(store)
        reference_data = _checked_reference(read_nasdaq_close_reference(), body.tradeDate, now)
        generated = reference_data["generated"]
        reference = reference_data["securities"][body.assetType]
        adapter = FutuMarketAdapter(**credential.values)
        snapshot = adapter.get_us_close_snapshot({symbol: entry["aliases"] for symbol, entry in reference.items()},
                                                 body.assetType, open_at, close_at)
        if _credential(store) != credential:
            _error("configuration_changed", "富途账号配置在取数期间变更", 503)
    except (FutuMarketError, LotSizeError) as error:
        _error(error.code, str(error), 503)
    except NasdaqReferenceError as error:
        _error("upstream_unavailable", str(error), 503)
    finally:
        _acquisition.release()

    response.headers["Cache-Control"] = "no-store"
    return {
        "contractVersion": CONTRACT_VERSION, "market": "US", "assetType": body.assetType,
        "tradeDate": body.tradeDate.isoformat(), "closeAt": close_at.isoformat(), "priceAdjustment": "unadjusted",
        "units": _units(body.assetType),
        "turnoverDenominatorField": TURNOVER_FIELDS[body.assetType][1],
        "source": snapshot["source"],
        **_response_data(snapshot, reference, generated, reference_data["excluded"][
            "unclassified_stock_name" if body.assetType == "STOCK" else "non_etf_product"], directory),
    }

@router.post("/market/us-intraday-snapshot")
def market_us_intraday_snapshot(body: UsIntradayRequest, response: Response):
    now = datetime.now(timezone.utc)
    day = body.tradeDate
    if day != now.astimezone(US_ZONE).date():
        _error("invalid_request", "美股盘中只读当前纽约交易日", 422)
    directories = {kind: set(codes) for kind, codes in body.directorySymbols.items()}
    if (directories.keys() != set(ASSET_TYPES)
            or any(len(codes) != len(directories[kind]) for kind, codes in body.directorySymbols.items())):
        _error("invalid_request", "美股双池目录应分别使用去重的股票和 ETF 挂牌代码", 422)
    open_at, close_at = _regular_session(day, now)
    if not open_at <= now < close_at:
        _error("invalid_request", "美股盘中只读取常规交易时段", 422)
    if not _acquisition.acquire(blocking=False):
        _error("upstream_unavailable", "富途美股批量行情正在读取", 503)
    try:
        store = ReadOnlyProbeStore()
        credential = _credential(store)
        reference_data = _cached_intraday_reference(day, lambda: datetime.now(timezone.utc))
        references = reference_data["securities"]
        symbols = {kind: {symbol: entry["aliases"] for symbol, entry in pool.items()} for kind, pool in references.items()}
        adapter = FutuMarketAdapter(**credential.values)
        snapshot = adapter.get_us_intraday_snapshot(symbols, open_at, close_at)
        if _credential(store) != credential:
            _error("configuration_changed", "富途账号配置在取数期间变更", 503)
    except (FutuMarketError, LotSizeError) as error:
        _error(error.code, str(error), 503)
    except NasdaqReferenceError as error:
        _error("upstream_unavailable", str(error), 503)
    finally:
        _acquisition.release()

    response.headers["Cache-Control"] = "no-store"
    return {
        "contractVersion": CONTRACT_VERSION, "market": "US", "tradeDate": day.isoformat(),
        "openAt": open_at.isoformat(), "closeAt": close_at.isoformat(), "priceAdjustment": "unadjusted",
        "source": snapshot["source"],
        "pools": {
            kind: {"units": _units(kind), "turnoverDenominatorField": TURNOVER_FIELDS[kind][1] if kind == "STOCK" else None,
                   **_response_data(snapshot["pools"][kind], references[kind], reference_data["generated"],
                                    reference_data["excluded"]["unclassified_stock_name" if kind == "STOCK" else "non_etf_product"],
                                    directories[kind])}
            for kind in ASSET_TYPES
        },
    }
