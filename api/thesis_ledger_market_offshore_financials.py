"""港美股票财报的 Data Token 只读入口。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from api.thesis_ledger_market_hk_close_snapshot import _credential
from data_provider.futu_market import FutuMarketAdapter, FutuMarketError
from data_provider.security_lot_size import LotSizeError
from src.services.thesis_ledger_probe_store import ReadOnlyProbeStore


router = APIRouter(dependencies=[Depends(require_contract_token)])


@router.get("/market/offshore-financials")
def market_offshore_financials(
    response: Response,
    symbol: Annotated[str, Query(pattern=r"^(?:[0-9]{5}\.HK|[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*\.US)$", max_length=32)],
    fiscalYear: Annotated[int, Query(ge=1900, le=2100)],
    fiscalQuarter: Annotated[int, Query(ge=1, le=4)],
):
    if symbol == "00000.HK":
        _error("invalid_request", "港股证券代码不能为零", 422)
    store = ReadOnlyProbeStore()
    credential = _credential(store)
    try:
        value = FutuMarketAdapter(**credential.values).get_offshore_financials(symbol, fiscalYear, fiscalQuarter)
        if _credential(store) != credential:
            _error("configuration_changed", "富途账号配置在财报取数期间变更", 503)
    except (FutuMarketError, LotSizeError) as error:
        if error.code == "not_found":
            _error(error.code, str(error), 404)
        if error.code == "invalid_request":
            _error(error.code, str(error), 422)
        _error(error.code, str(error), 503)
    response.headers["Cache-Control"] = "no-store"
    return {"contractVersion": CONTRACT_VERSION, **value}
