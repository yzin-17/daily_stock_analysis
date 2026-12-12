"""共享订阅的 SDK 调用、收线合同与隔离专库验收。"""

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime
import os
from pathlib import Path
import secrets
import socket
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest
import uvicorn

from api.data_app import create_app
from api import thesis_ledger_minute_collection as collection
from api.thesis_ledger_minute_subscriptions import ScreeningMinuteSubscriptions
from data_provider.futu_market import FutuMarketError
from data_provider.futu_minute_subscription import FutuFiveMinuteConnection
from src.data.minute_postgres import connect
from src.services import thesis_ledger_provider_runtime as providers
from tests.test_configured_market_routes import apply, store  # noqa: F401


TENCENT = "00700.HK"
CODE = "HK.00700"
DAY = "2026-11-30"


def stamp(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}+08:00")


class OpenDFixture:
    """SDK 连接的受控缓存，另一个连接已订阅中国移动。"""

    RET_OK = 0
    KLType = SimpleNamespace(K_5M="K_5M")
    SubType = SimpleNamespace(K_5M="K_5M")
    AuType = SimpleNamespace(NONE="NONE")
    UserInfoField = SimpleNamespace(QOTRIGHT="QOTRIGHT")

    class CurKlineHandlerBase:
        def on_recv_rsp(self, packet):
            return 0, packet

    def __init__(self):
        self.own = set()
        self.other = {"HK.00941"}
        self.quota = 2
        self.connection = 11
        self.right = "LV1"
        self.releases = []
        self.reads = []
        self.cache = {}
        self.closed = False
        self.handler = None
        self.allow_release = True

    def set_handler(self, handler):
        self.handler = handler

    def OpenQuoteContext(self, host, port, is_async_connect):
        assert (host, port, is_async_connect) == ("fixture.local", 11111, True)
        return self

    def set_sync_query_connect_timeout(self, value):
        assert value > 0

    def get_login_user_id(self):
        return 42

    def get_sync_conn_id(self):
        return self.connection

    def query_subscription(self, *, is_all_conn):
        assert is_all_conn is False
        return 0, {"sub_list": {"K_5M": sorted(self.own)}, "remain": self.quota - len(self.other | self.own)}

    def get_user_info(self, fields):
        assert fields == ["QOTRIGHT"]
        return 0, {"hk_qot_right": self.right}

    def subscribe(self, codes, kinds, *, subscribe_push):
        assert kinds == ["K_5M"] and subscribe_push is True
        assert not (set(codes) & self.own)
        assert len(self.own | self.other | set(codes)) <= self.quota
        self.own.update(codes)
        return 0, None

    def unsubscribe(self, codes, kinds):
        assert kinds == ["K_5M"] and set(codes) <= self.own
        self.releases.append(codes)
        if not self.allow_release:
            return -1, "暂未到允许反订阅的时刻"
        self.own.difference_update(codes)
        return 0, None

    def push(self, label, close):
        self.cache[label] = {"code": CODE, "time_key": f"{DAY} {label}:00", "open": 350.0,
                             "high": 370.0, "low": 340.0, "close": close, "volume": 100, "turnover": 35000}
        if self.handler and CODE in self.own:
            # 推送的价格口径不明，故意令其收盘价与 NONE 读取不同。
            self.handler.on_recv_rsp(pd.DataFrame([{**self.cache[label], "k_type": "K_5M", "close": close / 2}]))

    def get_cur_kline(self, code, num, *, ktype, autype):
        assert code in self.own and num == 3 and ktype == "K_5M" and autype == "NONE"
        self.reads.append((code, ktype, autype))
        return 0, pd.DataFrame([self.cache[label] for label in sorted(self.cache)[-num:]])

    def close(self):
        self.closed = True


def test_own_quota_and_subscription_type():
    sdk, counts = OpenDFixture(), Counter()
    feed = FutuFiveMinuteConnection("fixture.local", 11111, counts, sdk)
    sdk.quota = 1
    assert feed.reconcile({TENCENT}) == set()
    assert counts["subscribeCalls"] == 0
    sdk.quota = 2
    assert feed.reconcile({TENCENT}) == {CODE}
    assert feed.reconcile({TENCENT}) == {CODE} and counts["subscribeCalls"] == 1
    sdk.right = "BMP"
    with pytest.raises(FutuMarketError, match="权限"):
        feed.reconcile({TENCENT})
    assert not sdk.reads
    sdk.allow_release = False
    assert feed.reconcile(set()) == {CODE} and feed.release_pending
    sdk.allow_release = True
    assert feed.reconcile(set()) == set() and not feed.release_pending
    assert sdk.releases == [[CODE], [CODE]] and sdk.other == {"HK.00941"}


def test_only_trading_session_closes_and_native_rows():
    sdk = OpenDFixture()
    for label in ("09:30", "09:35", "09:40", "12:05"):
        sdk.push(label, 355)
    sdk.cache["09:40"]["high"] = None
    when = stamp("09:35:03")
    closes = collection._closes(when.date(), when)
    valid = [c for c in closes if c <= when]
    assert len(closes) == 66 and stamp("12:05:00") not in closes
    window = collection._increment(pd.DataFrame(sdk.cache.values()), TENCENT, when, valid, 1)
    assert [p["timestamp"] for p in window["bars"]] == [stamp("09:35:00").isoformat()]
    assert window["sourcePriceBasis"]["adjustment"] == "none"


async def wait_for(predicate):
    async with asyncio.timeout(15):
        while not predicate():
            await asyncio.sleep(0.02)


@pytest.mark.skipif(os.getenv("DSA_ISOLATED_MAIN_DB") != "ledger_fixture", reason="通过仓库的隔离 PostgreSQL 入口执行")
def test_shared_subscriptions_over_worker_http_and_postgres(store, monkeypatch):  # noqa: F811
    assert os.getenv("DSA_POSTGRES_DB") == "dsa_fixture" and os.getenv("DSA_POSTGRES_HOST") == "127.0.0.1"
    store.save_provider_config("futu", {"requestId": "fixture", "enabled": True, "credentials": {
        "method": "opend", "values": {"host": "fixture.local", "port": "11111"}}})
    apply(store, collection.KEY, {"providerId": "futu", "upstreamSource": "futu"})
    runtime = providers.ThesisLedgerProviderRuntime(store)
    monkeypatch.setattr(providers, "get_thesis_ledger_runtime", lambda: runtime)
    for name in ("THESIS_LEDGER_DSA_TOKEN", "THESIS_LEDGER_CONTROL_TOKEN"):
        monkeypatch.setenv(name, secrets.token_hex(24))
    sdk = OpenDFixture()
    clock = [stamp("09:34:50")]
    collector = collection.MinuteSubscriptionCollector(
        runtime=lambda: runtime, now=lambda: clock[0],
        connection=lambda host, port, counts: FutuFiveMinuteConnection(host, port, counts, sdk))
    service = ScreeningMinuteSubscriptions(collector)

    @asynccontextmanager
    async def lifespan(app):
        app.state.screening_minute_subscriptions = service
        try:
            yield
        finally:
            await service.stop()

    async def scenario(url):
        script = Path(__file__).resolve().parents[2] / "thesis-ledger/scripts/local-runtime/screening-minute-subscriptions.mjs"

        async def worker(phase):
            pass_keys = ("PATH", "HOME", "DSA_ISOLATED_MAIN_DB", "THESIS_LEDGER_DSA_TOKEN", "THESIS_LEDGER_CONTROL_TOKEN")
            env = {k: os.environ[k] for k in pass_keys if k in os.environ}
            env.update(DSA_BASE_URL=url, DATABASE_URL="postgresql://unused@127.0.0.1:1/unused",
                       REDIS_URL="redis://127.0.0.1:1", CREDENTIAL_ENCRYPTION_KEY=secrets.token_hex(24))
            child = await asyncio.create_subprocess_exec("node", str(script), phase, env=env)
            async with asyncio.timeout(30):
                assert await child.wait() == 0

        async def tick(when):
            clock[0] = stamp(when)
            prior = service.state
            service.wake.set()
            await wait_for(lambda: service.state is not prior)
            assert service.state["error"] is None, service.state

        async with httpx.AsyncClient(base_url=url, trust_env=False) as http:
            path = "/api/v1/thesis-ledger/control/minute-subscriptions"
            assert (await http.put(path, json={"symbols": [TENCENT]})).status_code == 401
            sdk.push("09:35", 350)
            await worker("both")
            await wait_for(lambda: service.state["active"] == [TENCENT])
            assert not sdk.reads
            sdk.push("09:35", 359.2)
            sdk.push("09:40", 351)
            await tick("09:35:03")
            assert service.state["observationsWritten"] == 1 and len(sdk.reads) == 1
            await worker("second")
            sdk.push("09:35", 359.2)
            await tick("09:36:01")
            assert not sdk.releases and len(sdk.reads) == 1
            sdk.push("09:40", 360.0)
            sdk.push("09:45", 349)
            await tick("09:40:04")
            assert service.state["observationsWritten"] == 2 and len(sdk.reads) == 2
            assert service.state["subscribeCalls"] == 1
            # 模拟重连丢失订阅，OpenD 重推同值缓存。专库仍只保留两次首次观察。
            sdk.connection += 1
            sdk.own.clear()
            sdk.push("09:40", 360.0)
            await tick("09:40:12")
            assert service.state["subscribeCalls"] == 2 and len(sdk.reads) == 3
            assert service.state["observationsWritten"] == 2
            read = {"contractVersion": 1, "purpose": "interactive-chart", "requestId": "m2-chart", "symbol": TENCENT,
                    "routeKey": collection.KEY, "routeTarget": collection.PIN, "start": DAY, "end": DAY}

            async def bars(at):
                return await http.post(
                    "/api/v1/thesis-ledger/market/chart-bars",
                    headers={"Authorization": "Bearer " + os.environ["THESIS_LEDGER_DSA_TOKEN"]},
                    json={**read, "screeningAsOf": stamp(at).isoformat()})
            assert (await bars("09:35:02.999999")).status_code == 422
            assert len((await bars("09:40:03.999999")).json()["bars"]) == 1
            window = (await bars("09:40:13")).json()
            assert window["sourcePriceBasis"]["adjustment"] == "none"
            assert [(p["close"], datetime.fromisoformat(p["timestamp"]), datetime.fromisoformat(p["availableAt"]))
                    for p in window["bars"]] == [
                (359.2, stamp("09:35:00"), stamp("09:35:03")), (360, stamp("09:40:00"), stamp("09:40:04"))]
            sdk.push("09:40", 360.0)
            await tick("09:40:15")
            assert len(sdk.reads) == 3 and service.state["observationsWritten"] == 2
            sdk.push("09:40", 360.5)
            await tick("09:40:23")
            assert (await bars("09:40:22.999999")).json()["bars"][-1]["close"] == 360
            corrected = (await bars("09:40:23")).json()["bars"][-1]
            assert corrected["close"] == 360.5 and datetime.fromisoformat(corrected["availableAt"]) == clock[0]
            await worker("none")
            await wait_for(lambda: service.state["active"] == [] and sdk.closed)
            assert sdk.releases == [[CODE]] and sdk.other == {"HK.00941"}
            receipt = (await http.get(path, headers={"Authorization": "Bearer " + os.environ["THESIS_LEDGER_CONTROL_TOKEN"]})).json()
            assert receipt == {"enabled": True, "requested": [], "active": [], "error": None, "subscribeCalls": 2,
                               "unsubscribeCalls": 1, "readCalls": 4, "observationsWritten": 3}
            with connect() as db:
                assert [db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
                        for table in ("minute_bar_facts", "minute_bar_observations")] == [3, 3]
            print("双规则、停一条、重连、全停的 SDK 订阅/反订阅/未复权读取/新增观察", receipt, flush=True)

    async def run():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            server = uvicorn.Server(uvicorn.Config(create_app(lifespan=lifespan), log_level="error", access_log=False))
            running = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                await wait_for(lambda: server.started)
                await scenario("http://127.0.0.1:" + str(sock.getsockname()[1]))
            finally:
                server.should_exit = True
                await running

    asyncio.run(run())
