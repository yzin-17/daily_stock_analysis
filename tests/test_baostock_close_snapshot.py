from contextlib import nullcontext
from datetime import date, datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI, testclient
import pytest

from api import thesis_ledger_market_close_snapshot as endpoint
from data_provider import baostock_query_process
from data_provider.baostock_close_snapshot import read_close_snapshot
from src.services.thesis_ledger_capability_contracts import CapabilityContractError


_DAY = "2026-11-23"
_FIELDS = "date code adjustflag tradestatus close preclose volume amount pctChg turn".split()
_STOCK = [_DAY, "sz.300058", "3", "1", "7.50", "7.00", "50", "375.00", "7.1429", "0.5000"]
_ETF = [_DAY, "sh.526000", "3", "1", "1.25", "1.25", "50", "62.50", "0", "336.423052"]
_SUSPENDED = [_DAY, "sz.000002", "3", "0", "3.06", "3.06", "0", "0.00", "0", ""]
_ZERO_VOLUME = [_DAY, "sh.511820", "3", "1", "1.25", "1.25", "0", "0.00", "0", "0"]


def _read(asset_type, rows, *, fields=_FIELDS, error_code="0"):
    calls = []

    def query(method, day):
        calls.append((method, day))
        return SimpleNamespace(fields=fields, data=rows, error_code=error_code)

    sdk = SimpleNamespace(
        query_daily_history_k_AStock=lambda date: query("STOCK", date),
        query_daily_history_k_ETF=lambda date: query("ETF", date),
    )
    result = read_close_snapshot(SimpleNamespace(_baostock_session=lambda: nullcontext(sdk)), _DAY, asset_type)
    assert calls == [(asset_type, _DAY)]
    return result


def test_stock_complete_snapshot_preserves_suspended_and_counts_beijing():
    beijing = [_DAY, "bj.920001", *_STOCK[2:]]
    snapshot = _read("STOCK", [_STOCK, _SUSPENDED, beijing])
    assert snapshot["source"]["dataset"] == "query_daily_history_k_AStock"
    assert snapshot["source"]["publishedAt"] is None
    assert snapshot["items"][0] == {
        "symbol": "300058.SZ", "tradingStatus": "normal", "hasTrade": True,
        "close": "7.50", "previousClose": "7.00", "volume": "50", "amount": "375.00",
        "pctChange": "7.1429", "turnoverRatePct": "0.5000",
    }
    assert snapshot["items"][1]["tradingStatus"] == "suspended"
    assert snapshot["items"][1]["turnoverRatePct"] is None
    assert snapshot["coverage"] == {
        "scope": "source_only", "sourceRows": 3, "byExchange": {"SH": 0, "SZ": 2},
        "excludedOutsideScope": 1, "traded": 1, "suspended": 1, "unknownStatus": 0,
        "eligibleByField": {"pctChange": 1, "amount": 1, "turnoverRatePct": 1},
    }


def test_etf_ranking_fields_have_independent_coverage():
    missing = [_DAY, "sz.159001", "3", "1", "1.50", "", "50", "75.00", "0", ""]
    snapshot = _read("ETF", [_ETF, _ZERO_VOLUME, missing])
    assert snapshot["source"]["dataset"] == "query_daily_history_k_ETF"
    assert snapshot["items"][0]["turnoverRatePct"] == "336.423052"
    assert snapshot["items"][1]["volume"] == "0"
    assert snapshot["items"][1]["hasTrade"] is False
    assert snapshot["items"][2]["previousClose"] is None
    assert snapshot["coverage"]["eligibleByField"] == {"pctChange": 1, "amount": 2, "turnoverRatePct": 1}


@pytest.mark.parametrize("rows,fields", [
    ([_STOCK, _STOCK], _FIELDS),
    ([_STOCK[:-1]], _FIELDS),
    ([_STOCK], _FIELDS[:-1] + ["close"]),
    ([["2026-11-20", *_STOCK[1:]]], _FIELDS),
    ([[_DAY, "hk.000001", *_STOCK[2:]]], _FIELDS),
    ([[_DAY, _STOCK[1], "2", *_STOCK[3:]]], _FIELDS),
    ([[_DAY, _STOCK[1], *_STOCK[2:-1], "NaN"]], _FIELDS),
])
def test_malformed_source_response_fails_as_a_unit(rows, fields):
    with pytest.raises(ValueError):
        _read("STOCK", rows, fields=fields)


def test_empty_and_failed_source_responses_fail_as_a_unit():
    with pytest.raises(RuntimeError):
        _read("STOCK", [])
    with pytest.raises(RuntimeError):
        _read("STOCK", [_STOCK], error_code="10002007")


@pytest.fixture
def api_client(monkeypatch):
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/api/v1/thesis-ledger")
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "close-snapshot-test-token")
    monkeypatch.setattr(endpoint, "calendar_fact", lambda *_: {"holidays": ["2026-10-01"],
                                                            "sessions": [{"endMinute": 900}]})
    return testclient.TestClient(app)


_PATH = "/api/v1/thesis-ledger/market/close-snapshot"
_AUTH = {"Authorization": "Bearer close-snapshot-test-token"}


def test_route_enforces_auth_type_and_calendar(api_client, monkeypatch):
    calls = []

    def read(day, kind):
        calls.append((day.isoformat(), kind))
        return _read(kind, [_ETF])

    monkeypatch.setattr(endpoint, "read_market_close_snapshot", read)
    requested = {"tradeDate": _DAY, "assetType": "ETF"}
    assert api_client.get(_PATH, params=requested).status_code == 401
    assert api_client.get(_PATH, params={**requested, "assetType": "FUND"}, headers=_AUTH).status_code == 422
    for rejected in ("2026-11-22", "2026-10-01", "2099-01-01", "2026-02-30"):
        assert api_client.get(_PATH, params={**requested, "tradeDate": rejected}, headers=_AUTH).status_code == 422
    assert not calls
    result = api_client.get(_PATH, params=requested, headers=_AUTH)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    body = result.json()
    assert body["closeAt"] == "2026-11-23T15:00:00+08:00"
    assert body["units"]["volume"] == "fund_unit"
    assert body["items"][0]["symbol"] == "526000.SH"
    assert calls == [(_DAY, "ETF")]


def test_market_close_rejects_intraday_and_accepts_exact_close(api_client):
    from fastapi import HTTPException

    day = date.fromisoformat(_DAY)
    with pytest.raises(HTTPException, match="尚未收盘"):
        endpoint._market_close(day, datetime(2026, 11, 23, 6, 59, tzinfo=timezone.utc))
    assert endpoint._market_close(day, datetime(2026, 11, 23, 7, tzinfo=timezone.utc)).hour == 15


def test_upstream_error_releases_slot_and_can_retry(api_client, monkeypatch):
    def fail(*_):
        raise CapabilityContractError("timeout", "upstream detail")

    monkeypatch.setattr(endpoint, "read_market_close_snapshot", fail)
    params = {"tradeDate": _DAY, "assetType": "STOCK"}
    response = api_client.get(_PATH, params=params, headers=_AUTH)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "timeout"
    monkeypatch.setattr(endpoint, "read_market_close_snapshot", lambda *_: _read("STOCK", [_STOCK]))
    response = api_client.get(_PATH, params=params, headers=_AUTH)
    assert response.status_code == 200
    assert response.json()["units"]["volume"] == "share"


def test_sdk_process_receives_exact_date_and_type(monkeypatch):
    monkeypatch.setattr(baostock_query_process, "_read", lambda payload: payload)
    assert baostock_query_process.read_market_close_snapshot(date.fromisoformat(_DAY), "ETF") == {
        "mode": "market-close-snapshot", "day": _DAY, "asset_type": "ETF",
    }
