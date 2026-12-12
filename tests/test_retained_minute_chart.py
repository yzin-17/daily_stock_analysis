from datetime import datetime
from unittest.mock import Mock

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import thesis_ledger_chart_retained_minute as retained
from api.thesis_ledger_chart_v3 import router
from src.services import thesis_ledger_provider_runtime as providers
from tests.test_configured_market_routes import apply, store  # noqa: F401


KEY = {"kind": "bar", "market": "HK", "assetType": "STOCK", "capability": "MINUTE_BAR",
       "timeframe": "5m", "adjustment": "none"}
TARGET = {"providerId": "futu", "upstreamSource": "futu"}
STAMP = "2026-11-30T10:49:58.721354+00:00"


@pytest.fixture
def endpoint(store, monkeypatch):  # noqa: F811
    store.save_provider_config("futu", {"requestId": "m1", "enabled": True, "credentials": {
        "method": "opend", "values": {"host": "synthetic.local", "port": "11111"}}})
    assert apply(store, KEY, TARGET)["effective"]["routes"][0]["targets"][0]["eligible"]
    runtime = providers.ThesisLedgerProviderRuntime(store)
    live = Mock(side_effect=AssertionError("专库读取不得调用行情来源"))
    monkeypatch.setattr(runtime, "execute_market_bars_v3", live)
    monkeypatch.setattr(providers, "get_thesis_ledger_runtime", lambda: runtime)
    monkeypatch.setenv("DSA_POSTGRES_PASSWORD", "fixture")
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "fixture")
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    client = TestClient(app)
    body = {"contractVersion": 1, "purpose": "interactive-chart", "requestId": "m1",
            "symbol": "00700.HK", "routeKey": KEY, "routeTarget": {**TARGET, "routeIndex": 0},
            "start": "2026-11-30", "end": "2026-11-30", "screeningAsOf": STAMP}

    def read(**changes):
        return client.post("/api/v1/thesis-ledger/market/chart-bars", json={**body, **changes},
                           headers={"Authorization": "Bearer fixture"})

    yield read
    live.assert_not_called()


def row(stamp, price=10):
    return {"source_label": "2026-11-30T09:35:00+08:00", "available_at": datetime.fromisoformat(stamp),
            "completion_status": "complete", "open": price, "high": price, "low": price, "close": price,
            "volume": 0, "amount": None, "series": {"exchange": "XHKG"}, "timestamp_convention": "interval-end",
            "source_price_basis": {"adjustment": "none", "method": "provider-native", "observedAt": stamp,
                                   "revision": {"origin": "local-observation", "contentHash": "a" * 64}}}


def test_only_visible_rows_and_partial_coverage(endpoint, monkeypatch):
    read = Mock(return_value=[row(STAMP)])
    monkeypatch.setattr(retained, "read_routed_window", read)
    response = endpoint()
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["bars"]) == 1 and body["bars"][0]["availableAt"] == STAMP
    assert body["coverage"]["actualEnd"] == body["bars"][0]["timestamp"]
    assert body["provenance"] == {**TARGET, "routeIndex": 0, "effectivePolicyRevision": 1}
    assert read.call_args.kwargs["as_of"] == datetime.fromisoformat(STAMP)
    read.return_value = []
    assert endpoint().json()["error"]["code"] == "insufficient_coverage"
    read.side_effect = psycopg.OperationalError("fixture")
    assert endpoint().status_code == 503


def test_mixed_exchange_basis_and_session_labels_cannot_share_a_response(endpoint, monkeypatch):
    first = row(STAMP)
    for changes in ({"series": {"exchange": "XNAS"}}, {"timestamp_convention": "interval-start"},
                    {"source_price_basis": {**first["source_price_basis"], "fieldUnits": {"volume": "share"}}}):
        monkeypatch.setattr(retained, "read_routed_window", lambda *a, **kw: [first, {**first, **changes}])
        assert endpoint().json()["error"]["code"] == "invalid_response"


def test_later_price_basis_has_its_own_observation_time(endpoint, monkeypatch):
    point = row(STAMP)
    later = "2026-11-30T10:49:58.721355+00:00"
    point["source_price_basis"]["observedAt"] = later
    monkeypatch.setattr(retained, "read_routed_window", lambda *a, **kw: [point])
    body = endpoint(screeningAsOf=later).json()
    assert body["bars"][0]["availableAt"] == STAMP
    assert body["sourcePriceBasis"]["observedAt"] == later


def test_incomplete_database_config_returns_dependency_failure(endpoint, monkeypatch):
    monkeypatch.delenv("DSA_POSTGRES_HOST", raising=False)
    assert endpoint().status_code == 503


def test_control_identity_cutoff_and_disabled_store(endpoint, monkeypatch):
    lookup = Mock(side_effect=AssertionError("不可读的目标不能命中行情"))
    monkeypatch.setattr(retained, "read_routed_window", lookup)
    assert endpoint(routeTarget={**TARGET, "routeIndex": 1}).status_code == 403
    assert endpoint(screeningAsOf="2026-11-30T10:49:58").status_code == 422
    assert endpoint(screeningAsOf=None).status_code == 422
    assert endpoint(routeKey={**KEY, "capability": "DAILY_BAR", "timeframe": "1d"}).status_code == 422
    monkeypatch.delenv("DSA_POSTGRES_PASSWORD")
    assert endpoint().status_code == 501
    lookup.assert_not_called()
