"""ThesisLedger 的沪深股票与 ETF 收盘批量数据入口。"""

from datetime import date, datetime, time, timedelta, timezone
from threading import Lock
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Response

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from data_provider.baostock_query_process import read_market_close_snapshot
from src.services.thesis_ledger_capability_contracts import CapabilityContractError
from src.services.thesis_ledger_dependency_facts import calendar_fact

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = {"STOCK": Lock(), "ETF": Lock()}
_market_clock = ZoneInfo("Asia/Shanghai")


def _market_close(day: date, now: datetime) -> datetime:
    if day > now.astimezone(_market_clock).date():
        _error("invalid_request", "只读取已经收盘的沪深交易日", 422)
    fact = calendar_fact(day, day, now)
    if fact is None:
        _error("insufficient_coverage", "交易日超出可核验日历范围或日历暂不可用", 503)
    if day.weekday() >= 5 or day.isoformat() in fact["holidays"]:
        _error("invalid_request", "指定日期为沪深休市日", 422)
    close_minute = max(session["endMinute"] for session in fact["sessions"])
    close = datetime.combine(day, time.min, _market_clock) + timedelta(minutes=close_minute)
    if now < close:
        _error("invalid_request", "指定交易日尚未收盘", 422)
    return close


@router.get("/market/close-snapshot")
def market_close_snapshot(
    response: Response,
    trade_date: Annotated[str, Query(alias="tradeDate", pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")],
    asset_type: Annotated[Literal["STOCK", "ETF"], Query(alias="assetType")],
):
    try:
        day = date.fromisoformat(trade_date)
    except ValueError:
        _error("invalid_request", "tradeDate 必须是有效交易日期", 422)
    close = _market_close(day, datetime.now(timezone.utc))
    lock = _acquisition[asset_type]
    if not lock.acquire(blocking=False):
        _error("upstream_unavailable", "同类型收盘行情读取正在进行", 503)
    try:
        snapshot = read_market_close_snapshot(day, asset_type)
    except CapabilityContractError as error:
        _error(error.code, "BaoStock 收盘行情暂不可用", 503)
    finally:
        lock.release()

    response.headers["Cache-Control"] = "no-store"
    return {
        "contractVersion": CONTRACT_VERSION,
        "market": "CN",
        "tradeDate": trade_date,
        "assetType": asset_type,
        "closeAt": close.isoformat(),
        "priceAdjustment": "unadjusted",
        "units": {
            "price": "CNY",
            "amount": "CNY",
            "volume": "share" if asset_type == "STOCK" else "fund_unit",
            "pctChange": "percent",
            "turnoverRatePct": "percent",
        },
        **snapshot,
    }
