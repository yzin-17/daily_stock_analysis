"""沪深固定样本日线的 Data Token 只读入口。"""

from datetime import date
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from data_provider.baostock_query_process import read_factor_series
from src.services.thesis_ledger_capability_contracts import CapabilityContractError

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = Lock()


class FactorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: Annotated[list[Annotated[str, StringConstraints(pattern=r"^[0-9]{6}\.(SH|SZ)$")]], Field(min_length=6, max_length=24)]
    start: date
    end: date


@router.post("/market/factor-series")
def factor_series(data: FactorRequest, response: Response):
    if len(set(data.symbols)) != len(data.symbols) or not 0 < (data.end - data.start).days <= 366:
        _error("invalid_request", "请选择无重复的沪深股票与一年以内的区间", 422)
    if not _acquisition.acquire(blocking=False):
        _error("upstream_unavailable", "BaoStock 因子样本读取正在进行", 503)
    try:
        result = read_factor_series(data.symbols, data.start, data.end)
    except CapabilityContractError as error:
        _error(error.code, "BaoStock 因子样本暂不可读", 503)
    finally:
        _acquisition.release()
    response.headers["Cache-Control"] = "no-store"
    return {"contractVersion": CONTRACT_VERSION, **result}
