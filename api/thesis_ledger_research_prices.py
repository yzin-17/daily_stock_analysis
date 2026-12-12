"""Authenticated, bounded acquisition for a single research observation."""

from datetime import date, datetime
from threading import Lock
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query

from api.thesis_ledger_auth import _error, require_contract_token
from data_provider.baostock_query_process import read_research_window
from src.services.thesis_ledger_capability_contracts import CapabilityContractError

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = Lock()
_market_clock = ZoneInfo("Asia/Shanghai")


@router.get("/research/observation-price-inputs")
def research_observation_price_inputs(
    symbol: Annotated[str, Query(pattern=r"^(?:6\d{5}\.SH|[03]\d{5}\.SZ)$")],
    start: date,
    end: date,
):
    if not 0 < (end - start).days <= 62 or end >= datetime.now(_market_clock).date():
        _error("invalid_request", "只读取已结束且不超过 62 日的复核窗口", 422)
    if not _acquisition.acquire(blocking=False):
        _error("upstream_unavailable", "复核行情读取正在进行", 503)
    try:
        return read_research_window(symbol, start, end)
    except CapabilityContractError as error:
        _error(error.code, "复核行情来源暂不可用", 503)
    finally:
        _acquisition.release()
