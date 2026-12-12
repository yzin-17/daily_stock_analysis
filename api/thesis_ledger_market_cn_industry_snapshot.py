"""ThesisLedger 的沪深行业成分快照入口。"""

from concurrent.futures import Future
from threading import Lock

from fastapi import APIRouter, Depends, Request, Response

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from data_provider.baostock_query_process import SDK_TIMEOUT_SECONDS, read_cn_industry_snapshot
from src.services.thesis_ledger_capability_contracts import CapabilityContractError

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = Lock()
_pending: Future | None = None


def _read_shared_snapshot():
    global _pending
    with _acquisition:
        pending = _pending
        if pending is None:
            _pending = Future()
            acquisition = _pending
    if pending is not None:
        return pending.result(timeout=SDK_TIMEOUT_SECONDS)

    try:
        snapshot = read_cn_industry_snapshot()
        acquisition.set_result(snapshot)
        return snapshot
    except BaseException as error:
        acquisition.set_exception(error)
        raise
    finally:
        with _acquisition:
            _pending = None


def get_cn_industry_snapshot():
    try:
        return _read_shared_snapshot()
    except CapabilityContractError as error:
        _error(error.code, "BaoStock 沪深行业成分快照暂不可用", 503)
    except TimeoutError:
        _error("timeout", "BaoStock 沪深行业成分快照读取超时", 503)


@router.get("/market/cn-industry-snapshot")
def cn_industry_snapshot(request: Request, response: Response):
    if request.query_params:
        _error("invalid_request", "行业成分快照只读取最近一期", 422)
    snapshot = get_cn_industry_snapshot()
    response.headers["Cache-Control"] = "no-store"
    return {"contractVersion": CONTRACT_VERSION, "market": "CN", "assetType": "STOCK", **snapshot}
