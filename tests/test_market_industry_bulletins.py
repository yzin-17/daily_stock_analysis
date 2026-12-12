from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

from fastapi import HTTPException, Response
import pytest

from api import thesis_ledger_market_industry_bulletins as bulletins
from api import thesis_ledger_market_cn_industry_snapshot as industry
from api.thesis_ledger_market_industry_bulletins import read_industry_bulletins


def _item(id, clock):
    return {"id": id, "ctime": clock, "title": "行业电报", "brief": "消息正文",
            "stock_list": [{"StockID": "sh600036"}, {"StockID": "usAAPL"}]}


def test_industry_bulletins_preserve_same_second_records_and_left_boundary():
    cutoff = datetime(2026, 12, 10, 7, 18, 2, tzinfo=timezone.utc)
    end = int(cutoff.timestamp())
    start = int((cutoff - timedelta(days=2)).timestamp())
    pages = iter([
        (end + 1, [_item(1, end), _item(2, end - 2)]),
        (end - 1, [_item(2, end - 2), _item(3, end - 2), _item(4, start), _item(5, start - 1)]),
    ])

    def read(cursor, _deadline):
        wanted, rows = next(pages)
        assert cursor == wanted
        return rows

    result = read_industry_bulletins(cutoff, read, pace=lambda _: None)
    assert result["issue"] is None
    assert result["pages"] == 2
    assert [item["id"] for item in result["items"]] == ["1", "2", "3"]
    assert result["items"][0]["symbols"] == ["600036.SH"]
    assert result["items"][0]["url"] == "https://www.cls.cn/detail/1"


def test_industry_bulletins_pause_ranking_when_cursor_stalls():
    cutoff = datetime(2026, 12, 10, 7, 18, 2, tzinfo=timezone.utc)
    end = int(cutoff.timestamp())
    pages = iter([[_item(1, end - 1)], [_item(1, end - 1), _item(2, end - 1)]])
    result = read_industry_bulletins(cutoff, lambda *_: next(pages), pace=lambda _: None)
    assert result["issue"] == "source_cursor_stalled"
    assert [item["id"] for item in result["items"]] == ["1"]


def test_industry_bulletins_does_not_read_an_inactive_source(monkeypatch):
    store = SimpleNamespace(effective_policy_v3=lambda: {"contractVersion": 1, "enabled": False})
    monkeypatch.setattr(bulletins, "get_thesis_ledger_runtime", lambda: SimpleNamespace(store=store))
    monkeypatch.setattr(bulletins.requests, "Session", lambda **_: pytest.fail("来源关闭时不应取数"))
    with pytest.raises(HTTPException) as error:
        bulletins.industry_bulletins(datetime.now(timezone.utc), Response())
    assert error.value.status_code == 503


def test_industry_rank_and_bulletins_share_overlapping_membership_read(monkeypatch):
    started = Event()
    joined = Event()
    calls = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    def read():
        calls.append({"count": len(calls) + 1})
        started.set()
        assert joined.wait(3)
        return calls[-1]

    monkeypatch.setattr(industry, "Future", ObservedFuture)
    monkeypatch.setattr(industry, "read_cn_industry_snapshot", read)
    with ThreadPoolExecutor(2) as executor:
        first = executor.submit(industry.get_cn_industry_snapshot)
        assert started.wait(3)
        second = executor.submit(industry.get_cn_industry_snapshot)
        assert first.result(3) == second.result(3) == {"count": 1}
    assert industry.get_cn_industry_snapshot() == {"count": 2}
