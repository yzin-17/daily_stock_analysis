"""板块资讯入口的窗口、归属和来源中断合同。"""

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import thesis_ledger_news as api
from src.services import thesis_ledger_cn_industry_news as industry_news
from src.services.thesis_ledger_news_contract_v1 import NewsError, NewsRoute
from src.services.thesis_ledger_news_feed_contract_v1 import build_news_feed_response
from src.services.thesis_ledger_news_records import RawNewsRead, RawNewsRecord
from src.services.thesis_ledger_news_results import build_news_response


PATH = "/api/v1/thesis-ledger/market/cn-industry-news"
HEADERS = {"Authorization": "Bearer industry-news-test"}
START, END = "2026-12-08T07:18:02Z", "2026-12-10T07:18:02Z"
FETCHED = "2026-12-10T07:20:12Z"


def body(**overrides):
    return {"requestId": "industry-test", "industryCode": "J66", "providerId": "hithink",
            "symbol": "600036.SH", "publishedStart": START, "publishedEnd": END, **overrides}


def story(index):
    return RawNewsRecord(title=f"来源条目 {index}", url=f"https://example.com/news/{index}",
                         source_item_id=str(index), published_at="2026-12-09T12:00:00Z")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "industry-news-test")
    monkeypatch.setattr(api, "get_cn_industry_snapshot", lambda: {
        "classification": "证监会行业分类", "updatedOn": "2026-12-07", "source": {"providerId": "baostock"},
        "items": [{"symbol": "600036.SH", "industry": "J66货币金融服务"},
                  {"symbol": "600000.SH", "industry": "J66货币金融服务"},
                  {"symbol": "600600.SH", "industry": "C15酒、饮料和精制茶制造业"}],
    })
    app = FastAPI()
    app.include_router(api.build_news_router(object), prefix="/api/v1/thesis-ledger")
    return TestClient(app)


@pytest.mark.parametrize("interrupted", [False, True])
def test_timeline_attribution_preserves_covered_members_and_source_failure(client, monkeypatch, interrupted):
    seen_cursors = []

    def source(_runtime, query, *, target):
        assert target == ("hithink", "hithink-news-stock-timeline")
        seen_cursors.append(query.cursor)
        route = NewsRoute(providerId=target[0], upstreamSource=target[1],
                          policyRevision="effective:1", routeRevision="test")
        if query.cursor is None:
            raw = RawNewsRead(records=(story(1),), success=True, upstream_attempts=1,
                              next_cursor="next", truncated=True)
        elif interrupted:
            raw = RawNewsRead(errors=(NewsError(code="timeout", message="来源超时"),), upstream_attempts=1)
        else:
            raw = RawNewsRead(records=(story(1), story(2)), success=True, upstream_attempts=1)
        return build_news_response(query, route, raw, fetched_at=FETCHED)

    monkeypatch.setattr(industry_news, "execute_news_request", source)
    response = client.post(PATH, headers=HEADERS, json=body())
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    value = response.json()
    assert seen_cursors == [None, "next"]
    assert value["status"] == "partial"
    assert value["source"]["upstreamAttempts"] == 2
    assert value["coverage"]["totalMembers"] == 2 and not value["coverage"]["complete"]
    assert value["coverage"]["window"]["complete"] is not interrupted
    assert value["coverage"]["window"]["truncated"] is interrupted
    assert value["coverage"]["membersWithCompleteWindow"] == ([] if interrupted else ["600036.SH"])
    assert len(value["items"]) == (1 if interrupted else 2)
    assert all(row["attribution"] == {"basis": "security_timeline", "memberSymbols": ["600036.SH"]}
               and row["sourceUrls"] for row in value["items"])
    assert [error["code"] for error in value["errors"]] == (["timeout"] if interrupted else [])


def test_market_feed_does_not_attribute_without_related_instruments(client, monkeypatch):
    def source(_runtime, query, *, target):
        assert target == ("cls", "cls-roll")
        route = NewsRoute(providerId=target[0], upstreamSource=target[1],
                          policyRevision="effective:1", routeRevision="test")
        return build_news_feed_response(query, route, RawNewsRead(
            records=(story(1),), success=True, truncated=True, upstream_attempts=1,
        ), fetched_at=FETCHED)

    monkeypatch.setattr(industry_news, "execute_news_request", source)
    response = client.post(PATH, headers=HEADERS, json=body(providerId="cls", symbol=None))
    assert response.status_code == 200
    value = response.json()
    assert value["status"] == "partial" and value["items"] == []
    assert value["coverage"]["unattributedCount"] == value["coverage"]["observedCount"] == 1
    assert set(value["coverage"]["missingReasons"]) == {
        "pagination_truncated", "source_attribution_unavailable", "industry_members_not_covered",
    }


def test_rejects_missing_token_ineligible_members_and_oversized_window(client, monkeypatch):
    monkeypatch.setattr(industry_news, "execute_news_request",
                        lambda *_args, **_kwargs: pytest.fail("无效请求不可发往来源"))
    assert client.post(PATH, json=body()).status_code == 401
    assert client.post(PATH, headers=HEADERS, json=body(symbol="600600.SH")).status_code == 422
    assert client.post(PATH, headers=HEADERS, json=body(publishedStart="2026-12-07T07:18:02Z")).status_code == 422
