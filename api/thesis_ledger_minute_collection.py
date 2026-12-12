"""按港股交易日历把共享富途订阅中的已收线增量写入分钟专库。"""

from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from api.thesis_ledger_chart_v3 import chart_response
from data_provider.futu_lot_size import validate_opend_endpoint
from data_provider.futu_market import FutuMarketError
from data_provider.futu_minute import normalize_futu_minute
from data_provider.futu_minute_subscription import FutuFiveMinuteConnection
from src.data.minute_postgres import write_window
from src.services.thesis_ledger_bar_cache_contract import BarCacheRequest
from src.services.thesis_ledger_bar_cache_context_v3 import stable_bar_cache_facts
from src.services.thesis_ledger_multimarket_calendar import multimarket_calendar_fact
from src.services.thesis_ledger_minute_contract_v1 import MARKET_TIMEZONES
from src.services.thesis_ledger_provider_runtime import ProviderExecution, get_thesis_ledger_runtime


ZONE = ZoneInfo("Asia/Hong_Kong")
KEY = {"kind": "bar", "market": "HK", "assetType": "STOCK", "capability": "MINUTE_BAR", "timeframe": "5m", "adjustment": "none"}
PIN = {"providerId": "futu", "upstreamSource": "futu", "routeIndex": 0}


def _route(symbol, day):
    return BarCacheRequest(contractVersion=1, consumer="thesis-ledger", requestId="screening-minute-subscriptions",
                           purpose="interactive-chart", capability="MINUTE_BAR", symbol=symbol,
                           routeKey=KEY, routeTarget=PIN, start=day.isoformat(), end=day.isoformat())


def _closes(day, observed, calendar=None):
    if calendar is None:
        calendar = multimarket_calendar_fact("HK", day, day, observed)
    if calendar is None:
        raise FutuMarketError("calendar_unavailable", "无法核验港股交易日历")
    if day.weekday() >= 5 or day.isoformat() in calendar["holidays"]:
        return ()
    sessions = next((override["sessions"] for override in calendar["sessionOverrides"] if override["date"] == day.isoformat()),
                    calendar["sessions"])
    start = datetime.combine(day, datetime.min.time(), ZoneInfo(calendar["timezone"]))
    return tuple(start + timedelta(minutes=minute) for session in sessions
                 for minute in range(session["startMinute"] + 5, session["endMinute"] + 1, 5))


def _increment(raw, symbol, observed, closes, revision, request=None):
    if raw.empty:
        return None
    eligible_labels = {close.strftime("%Y-%m-%d %H:%M:%S") for close in closes}
    raw = raw[raw["time_key"].isin(eligible_labels)]
    if raw.empty:
        return None
    if request is None:
        request = _route(symbol, observed.astimezone(ZONE).date()).model_dump()
    zone = MARKET_TIMEZONES[request["routeKey"]["market"]]
    frame = normalize_futu_minute(raw, zone, instrument_type="STOCK", timeframe="5m", observed_at=observed)
    frame = frame[frame["complete"]].copy()
    if frame.empty:
        return None
    # 富途现行五分钟绑定未声明成交量、成交额单位。
    frame.attrs["intradayFieldUnits"] = {"volume": "unknown", "amount": "unknown"}
    price = ProviderExecution(frame, "MINUTE_BAR", "STOCK", "futu", False, {"revision": revision},
                              ("futu",), ("futu",), upstream_source="futu", route_index=request["routeTarget"]["routeIndex"])
    return chart_response(request, price)


class MinuteSubscriptionCollector:
    def __init__(self, *, connection=FutuFiveMinuteConnection, runtime=get_thesis_ledger_runtime,
                 now=lambda: datetime.now(timezone.utc)):
        self.open = connection
        self.runtime = runtime
        self.now = now
        self.feed = self.credential = None
        self.completed = {}
        self.day = None
        self.closes = ()
        self.counts = Counter(subscribeCalls=0, unsubscribeCalls=0, readCalls=0, observationsWritten=0)

    def close(self):
        if self.feed:
            self.feed.close()
        self.feed = self.credential = None
        self.completed.clear()

    def reconcile(self, wanted, still_wanted):
        if not wanted:
            if self.feed and not self.feed.reconcile(set()):
                self.close()
            return set()
        at = self.now()
        day = at.astimezone(ZONE).date()
        runtime = self.runtime()
        # 首批所有证券共用同一条港股股票 K_5M 主路由，逐次对照其生效资格和连接凭据。
        try:
            with stable_bar_cache_facts(runtime, _route(min(wanted), day)) as control:
                if not control["ready"]:
                    self.close()
                    raise FutuMarketError("route_unavailable", "当前主路由不能采集富途港股五分钟行情")
                snapshot = runtime.store.provider_credential_snapshot("futu")
                if snapshot != self.credential:
                    self.close()
                    host, port = validate_opend_endpoint(snapshot.values.get("host"), snapshot.values.get("port"))
                    self.feed = self.open(host, port, self.counts)
                    self.credential = snapshot
                identity = self.feed.identity
                self.feed.reconcile(wanted)
                if self.feed.identity != identity:
                    self.completed.clear()
                active = self.feed.active
                self.completed = {s: t for s, t in self.completed.items() if s in active}
        except FutuMarketError as exc:
            if exc.code == "permission_denied":
                self.close()
            raise
        except Exception:
            self.close()
            raise
        if self.day != day:
            self.closes = _closes(day, at)
            self.day = day
        finished = [close for close in self.closes if close <= at]
        if not finished:
            return active
        due = finished[-1].isoformat()
        labels = [close.strftime("%Y-%m-%d %H:%M:%S") for close in finished[-2:]]
        failure = None
        for symbol in sorted(active):
            observation = (due, self.feed.notice(symbol, labels))
            if self.completed.get(symbol) == observation or not still_wanted(symbol):
                continue
            try:
                with stable_bar_cache_facts(runtime, _route(symbol, day)) as facts:
                    if not facts["ready"] or runtime.store.provider_credential_snapshot("futu") != snapshot:
                        raise FutuMarketError("route_unavailable", "采集期间来源资格已改变")
                    raw = self.feed.read(symbol)
                    window = _increment(raw, symbol, self.now(), finished, facts["policyRevision"])
                if self.feed.session() != self.feed.identity or not still_wanted(symbol):
                    continue
                if window:
                    self.counts["observationsWritten"] += write_window(window, exchange="XHKG", changes_only=True)
                    if window["bars"][-1]["timestamp"] == due:
                        self.completed[symbol] = observation
            except Exception as exc:
                # 单只行情迟到或写入失败时，其他已订阅证券仍可落库，下次重试该只。
                failure = exc
        if failure:
            raise failure
        return active
