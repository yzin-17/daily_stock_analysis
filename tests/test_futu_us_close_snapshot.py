from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

from api import thesis_ledger_market_us_close_snapshot as endpoint
from data_provider.futu_market import FutuMarketError
from data_provider.futu_us_close_snapshot import _pool_result, _read_item
from data_provider.futu_us_intraday_snapshot import read_futu_us_intraday_snapshot
from data_provider.nasdaq_close_reference import US_ZONE


DAY = date(2026, 11, 27)
OPEN = datetime(2026, 11, 27, 9, 30, tzinfo=US_ZONE)
CLOSE = datetime(2026, 11, 27, 13, tzinfo=US_ZONE)
OBSERVED = datetime(2026, 11, 27, 17, tzinfo=US_ZONE)


def test_us_session_respects_early_close(monkeypatch):
    def verified_calendar(market, start, end, observation):
        assert (market, start, end, observation) == ("US", DAY, DAY, OBSERVED)
        return {"holidays": [], "sessions": [{"startMinute": 570, "endMinute": 960}],
                "sessionOverrides": [{"date": DAY.isoformat(), "sessions": [{"startMinute": 570, "endMinute": 780}]}]}

    monkeypatch.setattr(endpoint, "multimarket_calendar_fact", verified_calendar)
    assert endpoint._market_session(DAY, OBSERVED) == (OPEN, CLOSE)


def quote(at):
    return {"update_time": at, "last_price": 26, "prev_close_price": 25, "volume": 10, "turnover": 260,
            "suspension": False, "trust_valid": True, "trust_outstanding_units": 1, "turnover_rate": 1000,
            "listing_date": "1970-01-01", "pre_price": 23, "after_price": 27}


def test_regular_close_and_placeholder_have_independent_eligibility():
    item = _read_item("ETF", "US.ETF", DAY, quote("2026-11-27 13:00:00"), "ETF", OPEN, CLOSE, OBSERVED)
    assert item["hasTrade"] and item["close"] == "26" and item["amount"] == "260" and item["currency"] == "USD"
    assert item["previousClose"] is item["pctChange"] is item["turnoverRatePct"] is item["turnoverDenominator"] is None
    assert item["turnoverUnavailableReason"] == "placeholder_denominator"

    late = _read_item("ETF", "US.ETF", DAY, quote("2026-11-27 13:00:01"), "ETF", OPEN, CLOSE, OBSERVED)
    assert late["tradingStatus"] == "outside_regular_session" and not late["hasTrade"] and late["close"] is None


def test_prior_close_with_newer_base_row_cannot_be_returned():
    newer_timestamp = "2026-11-30 10:00:00"
    with pytest.raises(FutuMarketError) as error:
        _read_item("ETF", "US.ETF", DAY, quote(newer_timestamp), "ETF", OPEN, CLOSE,
                   datetime(2026, 11, 30, 17, tzinfo=US_ZONE))
    assert error.value.code == "window_unavailable"


def test_us_intraday_rejects_closed_session_before_acquisition(monkeypatch):
    class FrozenClock(datetime):
        @classmethod
        def now(cls, zone):
            return OBSERVED.astimezone(zone)

    monkeypatch.setattr(endpoint, "datetime", FrozenClock)
    monkeypatch.setattr(endpoint, "_regular_session", lambda day, now: (OPEN, CLOSE))
    request = endpoint.UsIntradayRequest(tradeDate=DAY, directorySymbols={"STOCK": [], "ETF": []})
    with pytest.raises(HTTPException) as error:
        endpoint.market_us_intraday_snapshot(request, Response())
    assert error.value.status_code == 422


def test_us_intraday_etf_keeps_amount_with_turnover_disabled():
    pool = ({"US.FUND": ("FUND", date(2026, 6, 1))}, [], [], [])
    market_quote = {**quote("2026-11-27 11:00:00"), "trust_outstanding_units": 2000, "turnover_rate": 0.5}
    batch_at = datetime(2026, 11, 27, 11, 0, 1, tzinfo=US_ZONE)
    snapshot = _pool_result(pool, {"US.FUND": market_quote}, "ETF", OPEN, CLOSE, batch_at,
                            batch_observations={"US.FUND": batch_at})
    item = snapshot["items"][0]
    assert item["lastPrice"] == "26" and item["amount"] == "260" and item["hasTrade"]
    assert item["turnoverRatePct"] is None and item["turnoverDenominator"] is None
    assert item["turnoverUnavailableReason"] == "denominator_date_unverified"
    assert item["batchObservedAt"] == batch_at.isoformat()


def test_us_intraday_rejects_missing_quote_rights_before_catalog():
    closed = []
    context = SimpleNamespace(get_global_state=lambda: (0, {"market_us": "AFTERNOON"}),
                              get_user_info=lambda _: (0, {"us_qot_right": "NO"}), close=lambda: closed.append(True))
    sdk = SimpleNamespace(OpenQuoteContext=lambda **_: context, RET_OK=0,
                          UserInfoField=SimpleNamespace(QOTRIGHT="QOTRIGHT"))
    with pytest.raises(FutuMarketError) as error:
        read_futu_us_intraday_snapshot(sdk, "fixture.invalid", 11111, {}, OPEN, CLOSE)
    assert error.value.code == "permission_denied" and closed == [True]
