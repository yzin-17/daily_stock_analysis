"""沪深同花顺盘中行情，供 Server 按市场会话生成榜单。"""

from datetime import datetime, timezone
from decimal import Decimal
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
import requests

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from src.services.thesis_ledger_hithink_quote import HiThinkQuoteError, HiThinkSnapshotAdapter
from src.services.thesis_ledger_probe_store import ReadOnlyProbeStore

router = APIRouter(dependencies=[Depends(require_contract_token)])
Symbol = Annotated[str, StringConstraints(pattern=r"^[0-9]{6}\.(SH|SZ)$")]


class IntradayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assetType: Literal["STOCK", "ETF"]
    symbols: list[Symbol] = Field(default_factory=list, max_length=3000)


def _decimal_text(value):
    if type(value) in (int, float):
        number = Decimal(str(value))
        if number.is_finite():
            return format(number, "f")
    return None


def _collect(adapter, request: IntradayRequest):
    deadline = monotonic() + 12
    rows, source_times = [], []
    expected_total = None
    batches = (range(4) if request.assetType == "STOCK" else
               range(0, len(request.symbols), 100))
    for offset in batches:
        timeout = min(3.0, deadline - monotonic())
        if timeout <= 0:
            raise HiThinkQuoteError("timeout", "同花顺批量快照读取超时")
        if request.assetType == "STOCK":
            data = adapter.fetch_stock_page(len(rows), timeout)
        else:
            batch = request.symbols[offset:offset + 100]
            data = adapter.fetch_etf_batch(batch, timeout)
        items = data.get("item")
        timestamp = data.get("timestamp")
        if (not isinstance(items, list) or any(not isinstance(row, dict) for row in items)
                or type(timestamp) is not int or timestamp <= 0):
            raise HiThinkQuoteError("invalid_response", "同花顺批量快照行或时间无效")
        source_times.append(timestamp)
        if request.assetType == "ETF" and any(row.get("thscode") not in batch for row in items):
            raise HiThinkQuoteError("invalid_response", "同花顺 ETF 批量快照返回请求范围外标的")
        rows.extend(items)
        if request.assetType == "STOCK":
            total = data.get("total")
            if expected_total is None:
                expected_total = total
            if type(total) is not int or total != expected_total or not items or len(rows) > total:
                raise HiThinkQuoteError("invalid_response", "同花顺股票快照分页总数不一致")
            if len(rows) == total:
                break
    if (request.assetType == "STOCK" and len(rows) != expected_total) or not rows:
        raise HiThinkQuoteError("insufficient_coverage", "同花顺批量快照未返回可用截面")
    return {
        "sourceTimestamps": source_times,
        "items": [{
            "symbol": row.get("thscode"),
            "price": _decimal_text(row.get("last_price")),
            "previousClose": _decimal_text(row.get("prev_price")),
            "amount": _decimal_text(row.get("turnover")),
            "volume": _decimal_text(row.get("volume")),
            "pctChange": _decimal_text(row.get("price_change_ratio_pct")),
            "turnoverRatePct": _decimal_text(row.get("turnover_ratio_pct")),
        } for row in rows],
    }


@router.post("/market/intraday-snapshot")
def market_intraday_snapshot(body: IntradayRequest, response: Response):
    if (body.assetType == "ETF") != bool(body.symbols) or len(set(body.symbols)) != len(body.symbols):
        _error("invalid_request", "ETF 快照须传入去重后的沪深代码，股票快照按全市场分页读取", 422)
    store = ReadOnlyProbeStore()
    credential = store.provider_credential_snapshot("hithink")
    provider = next((entry for entry in store.provider_registry() if entry["providerId"] == "hithink"), None)
    if not provider or not provider["enabled"] or provider["configVersion"] != credential.config_version:
        _error("not_configured", "同花顺账号未启用或配置正在变更", 503)
    started_at = datetime.now(timezone.utc)
    try:
        with requests.Session() as http:
            adapter = HiThinkSnapshotAdapter(api_key=credential.values.get("apiKey"), http_get=http.get)
            data = _collect(adapter, body)
        if store.provider_credential_snapshot("hithink") != credential:
            raise HiThinkQuoteError("configuration_changed", "同花顺凭据配置在读取期间变更")
    except HiThinkQuoteError as exc:
        _error(exc.code, str(exc), 503)
    response.headers["Cache-Control"] = "no-store"
    return {"contractVersion": CONTRACT_VERSION, "assetType": body.assetType,
            "startedAt": started_at.isoformat(), "observedAt": datetime.now(timezone.utc).isoformat(), **data}
