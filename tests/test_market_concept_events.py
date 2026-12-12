from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from api.thesis_ledger_market_concept_events import read_concept_events
from api.thesis_ledger_market_concept_memberships import read_concept_memberships
from src.services.thesis_ledger_hithink_quote import HiThinkQuoteError


END = datetime(2026, 12, 10, 7, 18, tzinfo=timezone.utc)
CATALOG = {"item": [{"thscode": "885573.TI", "name": "猪肉"}]}


def event(id, code, when, *, label="大涨"):
    return {"analysis_id": id, "domain": "INDEX", "tag_name": label,
            "link_url": f"https://flow.10jqka.com.cn/app/anomaly_analysis/?marketId=48&thsHqCode={code}",
            "first_publish_time": int(when.timestamp() * 1000)}


def test_known_nonconcept_index_is_outside_rankings_without_incomplete_status():
    current = event("1", "885573", END, label=None)
    history = event("2", "885573", END - timedelta(days=2))
    market_index = event("3", "1A0001", END)
    look_ahead = event("4", "885573", END + timedelta(minutes=1))
    result = read_concept_events(CATALOG, {
        "items": [look_ahead, current, current, market_index, history],
        "was_truncated": False,
    }, END)
    assert result["unresolvedIndexRows"] == 0
    assert [item["id"] for item in result["events"]] == ["1"]
    assert result["events"][0]["title"] == "异动解读"


def test_unknown_link_marks_incomplete_and_conflicting_duplicates_are_rejected():
    current = event("1", "885573", END)
    unknown = {**current, "link_url": "https://example.org/"}
    result = read_concept_events(CATALOG, {"items": [current, unknown], "was_truncated": True}, END)
    assert result["truncated"] is True
    assert result["unresolvedIndexRows"] == 1
    with pytest.raises(HiThinkQuoteError, match="重复"):
        read_concept_events(CATALOG, {
            "items": [current, {**current, "tag_name": "大跌"}],
            "was_truncated": False,
        }, END)


def test_concept_reverse_query_batches_symbols_and_distinguishes_empty_groups():
    symbols = [f"{600000 + index:06d}.SH" for index in range(101)]
    calls = []

    def fetch(batch):
        calls.append(batch)
        return {"item": [{"thscode": code, "index_list": []} for code in batch]}

    adapter = SimpleNamespace(fetch_concept_catalog=lambda: CATALOG, fetch_stock_concepts=fetch)
    result = read_concept_memberships(adapter, symbols)
    assert list(map(len, calls)) == [100, 1]
    assert result["stocks"] == [{"symbol": symbol, "conceptCodes": []} for symbol in symbols]
    assert result["effectiveDate"] is None

    adapter.fetch_stock_concepts = lambda _batch: {"item": []}
    with pytest.raises(HiThinkQuoteError, match="缺少股票分组"):
        read_concept_memberships(adapter, symbols[:1])
