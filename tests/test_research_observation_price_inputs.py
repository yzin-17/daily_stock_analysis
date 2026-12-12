from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import thesis_ledger_research_prices as http
from data_provider.baostock_research_prices import read_research_prices


def _response(fields, rows, final_code="0"):
    result = SimpleNamespace(fields=fields, error_code="0")
    iterator = iter(rows)

    def advance():
        result.row = next(iterator, None)
        if result.row is None:
            result.error_code = final_code
        return result.row is not None

    result.next = advance
    result.get_row_data = lambda: result.row
    return result


def test_research_capture_keeps_actual_rows_and_exhausts_both_action_queries():
    code = "sz.300058"
    sdk = Mock()
    sdk.query_history_k_data_plus.return_value = _response(["code", "date"], [
        [code, "2026-11-16"], [code, "2026-11-23"],
    ])
    sdk.query_adjust_factor.return_value = _response(["code", "dividOperateDate"], [])
    sdk.query_dividend_data.return_value = _response(["code", "dividOperateDate"], [[code, "2026-06-26"]])
    adapter = SimpleNamespace(_convert_stock_code=lambda _: code, _baostock_session=lambda: nullcontext(sdk))
    result = read_research_prices(adapter, "300058.SZ", "2026-11-16", "2026-11-23")
    assert result["status"] == "observed"
    assert result["bars"][-1]["date"] == "2026-11-23"
    assert result["actions"] == [{"year": 2026, "records": [{"code": code, "dividOperateDate": "2026-06-26"}]}]
    sdk.query_dividend_data.assert_called_once_with(code=code, year="2026", yearType="operate")


def test_partial_action_response_cannot_be_treated_as_no_actions():
    code = "sz.300058"
    sdk = Mock()
    sdk.query_history_k_data_plus.return_value = _response(["code", "date"], [
        [code, "2026-11-16"], [code, "2026-11-23"],
    ])
    sdk.query_adjust_factor.return_value = _response(["code", "dividOperateDate"], [], "1")
    adapter = SimpleNamespace(_convert_stock_code=lambda _: code, _baostock_session=lambda: nullcontext(sdk))
    with pytest.raises(RuntimeError, match="incomplete"):
        read_research_prices(adapter, "300058.SZ", "2026-11-16", "2026-11-23")


def test_route_checks_token_and_scope_before_acquisition(monkeypatch):
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "fixture")
    acquire = Mock(return_value={"status": "window_unavailable"})
    monkeypatch.setattr(http, "read_research_window", acquire)
    app = FastAPI()
    app.include_router(http.router)
    client = TestClient(app)
    path = "/research/observation-price-inputs"
    params = {"symbol": "300058.SZ", "start": "2026-11-16", "end": "2026-11-23"}
    auth = {"Authorization": "Bearer fixture"}
    assert client.get(path, params=params).status_code == 401
    assert client.get(path, params={**params, "end": "2099-12-01"}, headers=auth).status_code == 422
    assert client.get(path, params={**params, "symbol": "510300.SH"}, headers=auth).status_code == 422
    acquire.assert_not_called()
    assert client.get(path, params=params, headers=auth).json() == {"status": "window_unavailable"}
    acquire.assert_called_once()
