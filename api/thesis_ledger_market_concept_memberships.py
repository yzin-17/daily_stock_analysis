"""同花顺当前概念成分的批量股票反查入口。"""

from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
import requests

from api.thesis_ledger_auth import _error, require_contract_token
from api.thesis_ledger_market_cn_overview import _credential, _stable_response
from api.thesis_ledger_market_concept_events import read_concept_catalog
from src.services.thesis_ledger_hithink_quote import HiThinkQuoteError, HiThinkSnapshotAdapter
from src.services.thesis_ledger_probe_store import ReadOnlyProbeStore

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = Lock()


class MembershipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: Annotated[list[Annotated[str, StringConstraints(pattern=r"^[0-9]{6}\.(SH|SZ)$")]], Field(max_length=6000)]


def read_concept_memberships(adapter, symbols):
    deadline = monotonic() + 35
    catalog = read_concept_catalog(adapter.fetch_concept_catalog())
    stocks = []
    for start in range(0, len(symbols), 100):
        if monotonic() >= deadline:
            raise HiThinkQuoteError("timeout", "同花顺概念反查未在时限内覆盖全部证券")
        batch = symbols[start:start + 100]
        rows = adapter.fetch_stock_concepts(batch).get("item")
        if not isinstance(rows, list) or len(rows) != len(batch):
            raise HiThinkQuoteError("insufficient_coverage", "同花顺概念反查缺少股票分组")
        for symbol, row in zip(batch, rows):
            if not isinstance(row, dict) or row.get("thscode") != symbol or not isinstance(row.get("index_list"), list):
                raise HiThinkQuoteError("invalid_response", "同花顺概念反查股票身份不一致")
            codes = set()
            for index in row["index_list"]:
                code = index.get("thscode") if isinstance(index, dict) else None
                if not isinstance(code, str) or code not in catalog or index.get("type") != "cn_concept" or code in codes:
                    raise HiThinkQuoteError("invalid_response", "同花顺概念反查与当前目录不一致")
                codes.add(code)
            stocks.append({"symbol": symbol, "conceptCodes": sorted(codes)})
    return {
        "providerId": "hithink", "dataset": "ths-index-list-by-stock",
        "observedAt": datetime.now(timezone.utc).isoformat(), "effectiveDate": None,
        "concepts": [{"code": code, "label": label} for code, label in sorted(catalog.items())],
        "stocks": stocks,
    }


@router.post("/market/cn-concept-memberships")
def concept_memberships(data: MembershipRequest, response: Response):
    if len(data.symbols) != len(set(data.symbols)):
        _error("invalid_request", "同花顺概念反查股票代码须唯一", 422)
    if not _acquisition.acquire(blocking=False):
        _error("upstream_unavailable", "同花顺概念成分反查正在进行", 503)
    try:
        store = ReadOnlyProbeStore()
        credential = _credential(store, "hithink")
        with requests.Session() as session:
            adapter = HiThinkSnapshotAdapter(api_key=credential.values.get("apiKey"), http_get=session.get)
            memberships = read_concept_memberships(adapter, data.symbols)
        return _stable_response(store, "hithink", credential, response, memberships)
    except HiThinkQuoteError as error:
        _error(error.code, "同花顺概念成分反查暂不可读", 503)
    finally:
        _acquisition.release()
