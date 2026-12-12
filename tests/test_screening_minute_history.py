from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient as Client
import pandas as pd
import pytest

from api import thesis_ledger_minute_history as history
from api.thesis_ledger_chart_v3 import router
from api.thesis_ledger_minute_collection import KEY, PIN
from src.data.minute_postgres import connect, write_window
from src.services import thesis_ledger_provider_runtime as providers
from tests.test_configured_market_routes import apply, store  # noqa: F401


DAY = "2026-11-30"
SDK = SimpleNamespace(RET_OK=0, Market=SimpleNamespace(HK="HK", SH="SH", SZ="SZ"), SecurityType=SimpleNamespace(STOCK="STOCK"),
                      KLType=SimpleNamespace(K_5M="5m"), AuType=SimpleNamespace(NONE="none", QFQ="qfq", HFQ="hfq"))


class HistoryFeed:
    def __init__(self):
        self.owned = {"HK.00700"}
        self.remaining = 0
        self.rate_limit = False
        self.calls = []
        self.quota_checks = 0

    def get_history_kl_quota(self, *, get_detail):
        assert get_detail
        self.quota_checks += 1
        return 0, (len(self.owned), self.remaining, [{"code": code} for code in self.owned])

    def get_login_user_id(self):
        return 111

    def get_sync_conn_id(self):
        return 222

    def get_stock_basicinfo(self, market, stock_type, code_list):
        assert (market, stock_type) == (code_list[0].split(".")[0], "STOCK")
        return 0, pd.DataFrame([{"code": code_list[0], "stock_type": "STOCK"}])

    def request_history_kline(self, code, *, start, end, ktype, autype, max_count, page_req_key, extended_time):
        assert (ktype, autype, max_count, page_req_key, extended_time) == ("5m", "none", 1000, None, False)
        self.calls.append((code, start[-8:], end[-8:]))
        if self.rate_limit:
            return -1, "历史额度接口请求频繁", None
        if code not in self.owned:
            assert self.remaining > 0
            self.remaining -= 1
            self.owned.add(code)
        price = {"SH.600036": 42, "SZ.002371": 360}.get(code, 355)
        rows = [{"code": code, "time_key": t.strftime("%Y-%m-%d %H:%M:%S"),
                 "open": price, "high": price + 1, "low": price - 1, "close": price, "volume": 100, "turnover": price * 100}
                for t in pd.date_range(start, end, freq="5min")]
        return 0, pd.DataFrame(rows), None

    def close(self):
        pass


pytestmark = pytest.mark.skipif(os.getenv("DSA_ISOLATED_MAIN_DB") != "ledger_fixture", reason="使用 DSA 隔离 PostgreSQL 入口")


@pytest.fixture
def history_client(store, monkeypatch, request):  # noqa: F811
    key = {**KEY, "market": getattr(request, "param", "HK")}
    assert os.getenv("DSA_POSTGRES_DB") == "dsa_fixture"
    store.save_provider_config("futu", {"requestId": "m3", "enabled": True, "credentials": {
        "method": "opend", "values": {"host": "fixture.local", "port": "11111"}}})
    apply(store, key, {"providerId": "futu", "upstreamSource": "futu"})
    runtime = providers.ThesisLedgerProviderRuntime(store)
    monkeypatch.setattr(providers, "get_thesis_ledger_runtime", lambda: runtime)
    feed = HistoryFeed()
    monkeypatch.setattr(history, "_connection", lambda runtime: (SDK, feed))
    now = [datetime.fromisoformat(DAY + "T16:01:00+08:00")]
    monkeypatch.setattr(history, "_now", lambda: now[0])
    monkeypatch.setenv("DSA_MINUTE_HISTORY_NEW_SYMBOL_BUDGET", "1")
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "fixture")
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    def read(first, last, symbol="00700.HK", budget=False, as_of=None):
        body = {"contractVersion": 1, "purpose": "interactive-chart", "requestId": "m3", "routeKey": key,
                "routeTarget": PIN, "symbol": symbol, "start": DAY, "end": DAY,
                "screeningAsOf": (as_of or now[0]).isoformat(), "screeningHistory": {
                    "firstClose": f"{DAY}T{first}:00+08:00", "lastClose": f"{DAY}T{last}:00+08:00",
                    "useConfiguredBudget": budget}}
        with Client(app) as client:
            return client.post("/api/v1/thesis-ledger/market/chart-bars", json=body,
                               headers={"Authorization": "Bearer fixture"}).json()

    return read, feed, now


def test_history_gaps_quota_and_overlap(history_client):
    read, feed, now = history_client
    # 先形成专库中的中间收线，再并发申请相互重叠的窗口。
    assert len(read("09:45", "09:45")["bars"]) == 1
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: read("09:35", "09:55"), range(2)))
    assert [len(res["bars"]) for res in results] == [5, 5]
    assert feed.calls == [("HK.00700", "09:45:00", "09:45:00"), ("HK.00700", "09:35:00", "09:40:00"),
                          ("HK.00700", "09:50:00", "09:55:00")]
    checks = feed.quota_checks
    now[0] += timedelta(days=6)
    assert len(read("09:40", "09:50")["bars"]) == 5
    earlier = now[0] - timedelta(days=6, seconds=1)
    assert read("09:35", "09:55", as_of=earlier)["error"]["code"] == "insufficient_coverage"
    assert len(feed.calls) == checks == feed.quota_checks == 3
    assert len(read("09:55", "10:00")["bars"]) == 6
    assert feed.calls[-1] == ("HK.00700", "10:00:00", "10:00:00")

    # 已占证券在零余额下仍能补取。新证券须同时满足本地预算与上游余额。
    assert read("09:35", "09:35", "00941.HK", True)["error"]["code"] == "quota_unavailable"
    feed.remaining = 4
    assert read("09:35", "09:35", "00941.HK")["error"]["code"] == "quota_unavailable"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda s: read("09:35", "09:35", s, True), ["00941.HK", "00005.HK"]))
    assert sum("bars" in result for result in results) == 1
    assert [res["error"]["code"] for res in results if "error" in res] == ["quota_unavailable"]
    assert len(feed.calls) == 5 and len(feed.owned) == 2 and feed.remaining == 3
    with connect() as db:
        booked = db.execute("SELECT symbol FROM minute_history_reservations").fetchall()
        assert len(booked) == 1 and booked[0]["symbol"] in feed.owned

    feed.rate_limit = True
    assert read("10:05", "10:05")["error"]["code"] == "rate_limited"
    checks = feed.quota_checks
    assert read("10:05", "10:05")["error"]["code"] == "rate_limited"
    assert feed.quota_checks == checks and len(feed.calls) == 6
    assert len(read("09:35", "09:55")["bars"]) == 6
    with connect() as db:
        db.execute("UPDATE minute_history_backoff SET retry_at = clock_timestamp() - interval '1 second'")
    feed.rate_limit = False
    assert len(read("10:05", "10:05")["bars"]) == 7 and len(feed.calls) == 7
    # 老的本地预算预留到期后，富途当天的已占明细仍有最终决定权。
    with connect() as db:
        db.execute("UPDATE minute_history_reservations SET reserved_at = clock_timestamp() - interval '169 hours'")
    outsider = "00005.HK" if "HK.00941" in feed.owned else "00941.HK"
    assert read("09:35", "09:35", outsider)["error"]["code"] == "quota_unavailable"
    assert len(read("09:35", "09:35", outsider, True)["bars"]) == 1
    assert len(feed.calls) == 8
    print("腾讯补缺边界、有限预算竞争及限频恢复", feed.calls)


@pytest.mark.parametrize("history_client", ["CN"], indirect=True)
def test_shenzhen_shanghai_lunch_and_first_visibility(history_client):
    read, feed, now = history_client
    samples = [("600036.SH", "SH.600036", "XSHG"), ("002371.SZ", "SZ.002371", "XSHE")]
    feed.owned = {code for _, code, _ in samples}
    observed = datetime.fromisoformat(DAY + "T13:05:09+08:00")
    now[0] = observed

    for symbol, code, exchange in samples:
        # SDK 样本在午休也生成标签，实际入库由项目的沪深交易日历决定。
        window = read("11:25", "13:05", symbol)
        assert window["timestampConvention"] == "interval-end"
        assert window["routeKey"] == {**KEY, "market": "CN"}
        assert window["symbol"] == symbol
        bars = window["bars"]
        assert all(float(bar["close"]) == (42 if exchange == "XSHG" else 360) for bar in bars)
        labels = [datetime.fromisoformat(bar["timestamp"]) for bar in bars]
        assert [t.strftime("%H:%M") for t in labels] == ["11:25", "11:30", "13:05"]
        assert all(datetime.fromisoformat(bar["availableAt"]) == observed for bar in bars)
        assert all(bar["completionStatus"] == "complete" for bar in bars)
        earlier = observed - timedelta(microseconds=1)
        assert read("11:25", "13:05", symbol, as_of=earlier)["error"]["code"] == "insufficient_coverage"
        assert read("11:25", "13:05", symbol, as_of=observed)["bars"] == bars

        # 模拟同值窗口稍后再次到达，验证落库去重与首次可见时刻。
        later = (observed + timedelta(seconds=30)).isoformat()
        replay = {**window, "sourcePriceBasis": {**window["sourcePriceBasis"], "observedAt": later},
                  "bars": [{**bar, "availableAt": later} for bar in bars]}
        assert write_window(replay, exchange=exchange, changes_only=True) == 0
        with connect() as db:
            retained = db.execute("""
                SELECT series, closed_at, available_at, timestamp_convention
                FROM minute_bar_facts JOIN minute_bar_observations USING (series, closed_at, content_hash)
                WHERE series->>'symbol' = %s ORDER BY closed_at
            """, (symbol,)).fetchall()
        assert [row["closed_at"] for row in retained] == labels
        assert all(row["series"]["exchange"] == exchange and row["series"]["adjustment"] == "none"
                   and row["available_at"] == observed and row["timestamp_convention"] == "interval-end"
                   for row in retained)
        repeat = read("11:25", "13:05", symbol, as_of=datetime.fromisoformat(later))
        assert repeat["bars"] == bars and repeat["inputFingerprint"] == window["inputFingerprint"]
        assert feed.calls.count((code, "11:25:00", "13:05:00")) == 1
    assert len(feed.calls) == feed.quota_checks == 2 and feed.remaining == 0
