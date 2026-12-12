"""在隔离的真实 PostgreSQL 上验证生产采集函数、回放顺序与确认撤回。"""

from datetime import datetime, timedelta
from decimal import Decimal
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from data_provider.tencent_intraday import collect_five_minute_closes
from src.data.tencent_minute_postgres import read_as_of, read_close_as_of, record_observation
from src.services.thesis_ledger_minute_contract_v1 import MinutePoint, MinuteRequest


START = datetime.fromisoformat("2026-12-03T09:35:00+08:00")
SYMBOL = "600000.SH"
ISOLATED = pytest.mark.skipif(os.getenv("DSA_POSTGRES_DB") != "dsa_fixture", reason="使用隔离 PostgreSQL 入口")


@ISOLATED
def test_twenty_confirmed_prices_through_collector(monkeypatch):
    labels = [START + timedelta(minutes=i * 5) for i in range(20)]
    successor = labels[-1] + timedelta(minutes=5)
    native = [[t.strftime("%Y%m%d%H%M"), str(10+i), str(10+i), str(10+i), str(10+i), "100"]
              for i, t in enumerate([*labels, successor])]
    response = {"code": 0, "data": {"sh600000": {"qt": {"sh600000": ["1", "样本", "600000"]}, "m5": native}}}
    query = MinuteRequest(symbol=SYMBOL, instrument_type="STOCK", timeframe="5m", start="2026-12-03", end="2026-12-03")
    monkeypatch.setattr("data_provider.tencent_intraday.requests.get",
                        lambda *args, **kw: SimpleNamespace(json=lambda: response, raise_for_status=lambda: None))
    times = [successor + timedelta(seconds=i) for i in (1, 2)]
    with patch("data_provider.tencent_intraday.datetime", wraps=datetime) as clock:
        for observed in times:
            clock.now.return_value = observed
            assert collect_five_minute_closes(query, SimpleNamespace(timeout_seconds=1), labels=labels) == 20
    earlier = read_as_of(SYMBOL, labels[0], labels[-1], as_of=times[1]-timedelta(microseconds=1))
    assert len(earlier) == 20 and all(row["status"] == "pending" and row["ohlc"] is None for row in earlier)
    ready = read_as_of(SYMBOL, labels[0], labels[-1], as_of=times[1])
    assert [row["closed_at"] for row in ready] == labels
    assert all(row["confirmed_at"] == times[1] and row["first_seen_at"] == times[0] for row in ready)
    assert sum(row["ohlc"][3] for row in ready) / 20 == Decimal("19.5")


@ISOLATED
def test_missing_changed_duplicate_and_out_of_order():
    symbol = "000001.SZ"
    successor = START + timedelta(minutes=5)
    base = MinutePoint(timestamp=START.isoformat(), open=10., high=11., low=9., close=10.,
                       volume=1., amount=None, complete=None)
    revised = base.model_copy(update={"high": 12.})
    def store(second, point, latest=successor):
        t = successor + timedelta(seconds=second)
        return record_observation(symbol, t, latest, {START: point})

    def at(second):
        return read_close_as_of(symbol, START, as_of=successor+timedelta(seconds=second))

    store(0, base, START)
    store(1, base)
    assert store(1, base) == 0
    assert at(1)["status"] == "pending"
    store(3, base)
    store(2, None)
    assert at(2)["ohlc"] is None and at(3)["status"] == "pending"
    store(4, base)
    store(5, revised)
    assert at(4)["ohlc"][1] == 11 and at(5)["ohlc"] is None
    store(6, revised)
    store(7, revised.model_copy(update={"volume": 2.}))
    assert at(7)["confirmed_at"] == successor + timedelta(seconds=6)
    assert at(7)["first_seen_at"] == successor and at(7)["ohlc"][1] == 12
    assert at(4)["confirmed_at"] == successor + timedelta(seconds=4)
    with pytest.raises(ValueError, match="冲突"):
        store(6, base)
    assert at(7)["ohlc"][1] == 12
    store(8, None, None)
    store(9, revised)
    assert at(8)["ohlc"][1] == 12 and at(9)["confirmed_at"] == successor + timedelta(seconds=6)


def test_tracking_does_not_collect_for_other_primary(monkeypatch):
    from api import thesis_ledger_tencent_screening as screening

    targets = [
        {"providerId": "futu", "upstreamSource": "futu", "routeIndex": 0},
        {"providerId": "tencent", "upstreamSource": "tencent", "routeIndex": 1},
    ]
    store = SimpleNamespace(effective_policy_v3=lambda: {"enabled": True, "routes": [{"key": screening.KEY, "targets": targets}]})
    monkeypatch.setattr(screening, "get_thesis_ledger_runtime", lambda: SimpleNamespace(store=store))
    collector = screening.TencentTrackingCollector(collect=lambda *a, **kw: pytest.fail("触发了候选来源采集"))
    collector.poll({"600036.SH", "002371.SZ"})
    assert not collector.last
