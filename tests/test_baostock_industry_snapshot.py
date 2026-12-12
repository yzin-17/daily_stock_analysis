from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI, testclient
import pytest

from api import thesis_ledger_market_cn_industry_snapshot as endpoint
from data_provider.baostock_industry_snapshot import normalize_industry_snapshot, read_industry_snapshot
from src.services.thesis_ledger_capability_contracts import CapabilityContractError

FIELDS = "updateDate code code_name industry industryClassification".split()
DAY = "2026-12-07"
OBSERVED = datetime(2026, 12, 9, 17, 50, 33, tzinfo=timezone.utc)
STANDARD = "证监会行业分类"
BANK = [DAY, "sh.600000", "浦发银行", "J66货币金融服务", STANDARD]
UNCLASSIFIED = [DAY, "sz.000001", "样本证券", "", STANDARD]
BEIJING = [DAY, "bj.920001", "范围外", "Z99样例", STANDARD]


def test_preserves_source_date_classification_and_coverage():
    result = normalize_industry_snapshot(FIELDS, [BANK, UNCLASSIFIED, BEIJING], OBSERVED)
    assert result["updatedOn"] == DAY
    assert result["classification"] == STANDARD
    assert result["source"]["observedAt"] == OBSERVED.isoformat()
    assert result["coverage"] == {"scope": "source_only", "sourceRows": 3, "byExchange": {"SH": 1, "SZ": 1},
                                  "classifiedByExchange": {"SH": 1, "SZ": 0}, "unclassified": 1,
                                  "excludedOutsideScope": 1}
    assert result["items"] == [{"symbol": "000001.SZ", "name": "样本证券", "industry": None},
                               {"symbol": "600000.SH", "name": "浦发银行", "industry": "J66货币金融服务"}]


@pytest.mark.parametrize("other", [BANK, ["2026-12-08", *UNCLASSIFIED[1:]], [*UNCLASSIFIED[:-1], "申万一级行业"],
                                    ["2099-01-01", *UNCLASSIFIED[1:]]])
def test_rejects_duplicate_mixed_or_future_rows(other):
    with pytest.raises(ValueError):
        normalize_industry_snapshot(FIELDS, [BANK, other], OBSERVED)


def test_sdk_silent_paging_failure_cannot_publish_partial_snapshot():
    checks = iter((True, False))
    response = SimpleNamespace(fields=FIELDS, error_code="0", per_page_count="1", data=[BANK],
                               next=lambda: next(checks), get_row_data=lambda: BANK)
    sdk = SimpleNamespace(query_stock_industry=lambda: response)
    adapter = SimpleNamespace(_baostock_session=lambda: nullcontext(sdk))
    with pytest.raises(RuntimeError, match="分页未读完"):
        read_industry_snapshot(adapter)


def test_latest_route_uses_data_token_and_releases_lock_after_failure(monkeypatch):
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/api/v1/thesis-ledger")
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "industry-snapshot-test-token")
    client = testclient.TestClient(app)
    path = "/api/v1/thesis-ledger/market/cn-industry-snapshot"
    auth = {"Authorization": "Bearer industry-snapshot-test-token"}
    calls = 0

    def source():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise CapabilityContractError("timeout", "源超时")
        return normalize_industry_snapshot(FIELDS, [BANK], OBSERVED)

    monkeypatch.setattr(endpoint, "read_cn_industry_snapshot", source)
    assert client.get(path).status_code == 401
    assert client.get(path, params={"tradeDate": DAY}, headers=auth).status_code == 422
    assert calls == 0
    failed = client.get(path, headers=auth)
    assert failed.status_code == 503
    assert failed.json()["detail"]["code"] == "timeout"
    ready = client.get(path, headers=auth)
    assert ready.status_code == 200
    assert ready.headers["Cache-Control"] == "no-store"
    assert ready.json()["market"] == "CN"
    assert ready.json()["assetType"] == "STOCK"
    assert ready.json()["updatedOn"] == DAY
