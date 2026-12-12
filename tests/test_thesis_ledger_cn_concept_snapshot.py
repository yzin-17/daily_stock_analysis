"""同花顺概念成分的 Data Token 入口和来源边界。"""

from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient as FastApiTestClient
import pytest

from api import thesis_ledger_market_cn_overview as api


PATH = "/api/v1/thesis-ledger/market/cn-concept-snapshot"
HEADERS = {"Authorization": "Bearer concept-test"}
CODE = "885545.TI"


@pytest.fixture
def source(monkeypatch):
    credential = SimpleNamespace(config_version=9, values={"apiKey": "concept-test"})
    store = SimpleNamespace(provider_credential_snapshot=lambda _: credential,
                            provider_registry=lambda: [{"providerId": "hithink", "enabled": True, "configVersion": 9}])
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "concept-test")
    monkeypatch.setattr(api, "ReadOnlyProbeStore", lambda: store)
    calls = []
    catalog = [{"thscode": CODE, "name": "汽车电子"}]
    members = [{"thscode": "603786.SH", "ticker": "603786", "name": "科博达"},
               {"thscode": "920012.BJ", "ticker": "920012", "name": "样本"}]

    def get(url, *, params, headers, allow_redirects, **_):
        calls.append((url.rsplit("/", 1)[-1], params))
        assert headers["X-api-key"] == "concept-test" and allow_redirects is False
        rows = catalog if url.endswith("/ths-index-list") else members
        return SimpleNamespace(status_code=200, headers={}, json=lambda: {
            "code": 0, "data": {"timestamp": 1796894716585, "item": rows},
        })

    @contextmanager
    def session():
        yield SimpleNamespace(get=get)

    monkeypatch.setattr(api.requests, "Session", session)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1/thesis-ledger")
    return FastApiTestClient(app), calls, members


def test_concept_preserves_provider_timestamp_and_exchange_codes(source):
    client, calls, _ = source
    response = client.get(PATH, params={"conceptCode": CODE}, headers=HEADERS)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert calls == [("ths-index-list", {"tag": "cn_concept"}), ("ths-stock-list", {"thscode": CODE})]
    body = response.json()
    assert body["concept"] == {"code": CODE, "label": "汽车电子", "classification": "cn_concept"}
    assert body["source"] == {"providerId": "hithink", "dataset": "ths-stock-list",
                              "sourceTimestamp": "2026-12-10T17:25:16.585000+08:00",
                              "observedAt": body["source"]["observedAt"], "effectiveDate": None}
    assert body["source"]["observedAt"].endswith("+08:00")
    assert body["items"] == [{"symbol": "603786.SH", "name": "科博达"}, {"symbol": "920012.BJ", "name": "样本"}]


def test_concept_rejects_history_and_unknown_id_before_reading_members(source):
    client, calls, _ = source
    assert client.get(PATH, params={"conceptCode": CODE}).status_code == 401
    assert client.get(PATH, params={"conceptCode": CODE, "tradeDate": "2026-12-09"}, headers=HEADERS).status_code == 422
    assert calls == []
    assert client.get(PATH, params={"conceptCode": "885546.TI"}, headers=HEADERS).status_code == 404
    assert calls == [("ths-index-list", {"tag": "cn_concept"})]


def test_concept_rejects_duplicate_member_codes(source):
    client, _, members = source
    members.append(members[0])
    response = client.get(PATH, params={"conceptCode": CODE}, headers=HEADERS)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "invalid_response"
