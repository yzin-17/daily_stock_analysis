from datetime import datetime
from decimal import Decimal

import pytest

from src.data.minute_postgres import MinuteSeries, _rows, write_window


@pytest.fixture
def window():
    return {
        "symbol": "00700.HK",
        "routeKey": {"kind": "bar", "capability": "MINUTE_BAR", "market": "HK",
                     "assetType": "STOCK", "timeframe": "5m", "adjustment": "none"},
        "sourcePriceBasis": {"adjustment": "none", "method": "provider-native", "observedAt": "2026-11-30T09:35:01+08:00"},
        "provenance": {"providerId": "futu", "upstreamSource": "futu"}, "inputFingerprint": "a" * 64,
        "session": "regular", "timestampConvention": "interval-start",
        "bars": [{"timestamp": "2026-11-30T09:30:00+08:00", "availableAt": "2026-11-30T09:35:01+08:00",
                  "completionStatus": "complete", "open": 1, "low": 1, "high": 2, "close": Decimal("1.00000000000000001"),
                  "volume": 0, "amount": None}],
    }


def test_start_label_and_exact_price(window):
    series = MinuteSeries.from_response(window, exchange="XHKG")
    facts, observations = _rows(window, series)
    assert facts[0][1] == datetime.fromisoformat("2026-11-30T09:35:00+08:00")
    assert facts[0][9:12] == (Decimal("1.00000000000000001"), 0, None)
    assert observations[0][2] == datetime.fromisoformat(window["bars"][0]["availableAt"])
    window["bars"][0]["close"] = Decimal("1.0000000000000000100")
    assert _rows(window, series)[0][0][2] == facts[0][2]
    window["bars"][0]["availableAt"] = "2026-11-30T09:34:59+08:00"
    with pytest.raises(ValueError, match="收线"):
        write_window(window, exchange="XHKG")


def test_source_observation_covers_the_visible_price(window):
    window["sourcePriceBasis"]["observedAt"] = "2026-11-30T09:35:00+08:00"
    with pytest.raises(ValueError, match="来源观测"):
        write_window(window, exchange="XHKG")


@pytest.mark.parametrize("status", ["unknown", "incomplete"])
def test_unconfirmed_points_do_not_write(window, status):
    window["bars"][0]["completionStatus"] = status
    write_window(window, exchange="XHKG")


@pytest.mark.parametrize("key,value", [("market", "US"), ("timeframe", "1d"), ("adjustment", "forward")])
def test_exact_minute_route(window, key, value):
    window["routeKey"][key] = value
    with pytest.raises(ValueError):
        write_window(window, exchange="XHKG")
