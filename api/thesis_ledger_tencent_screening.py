"""沪深五分钟跟踪共用一次腾讯采集。"""

from datetime import datetime, timedelta, timezone
from threading import Lock
from zoneinfo import ZoneInfo

from api.thesis_ledger_minute_collection import _closes
from data_provider.tencent_intraday import collect_five_minute_closes
from src.services.thesis_ledger_bar_cache_contract import BarCacheRequest
from src.services.thesis_ledger_bar_cache_context_v3 import stable_bar_cache_facts
from src.services.thesis_ledger_capability_contracts import ReadContext
from src.services.thesis_ledger_dependency_facts import calendar_fact
from src.services.thesis_ledger_minute_contract_v1 import MinuteRequest
from src.services.thesis_ledger_provider_runtime import get_thesis_ledger_runtime

ZONE = ZoneInfo("Asia/Shanghai")
KEY = dict(kind="bar", market="CN", assetType="STOCK", capability="MINUTE_BAR", timeframe="5m", adjustment="none")
TARGET = dict(providerId="tencent", upstreamSource="tencent", routeIndex=0)


def _labels(at):
    day = at.astimezone(ZONE).date()
    start = day - timedelta(days=7)
    cal = calendar_fact(start, day, at)
    period = timedelta(minutes=5)
    if not cal or not any(abs(close - at) <= period for close in _closes(day, at, cal)):
        return []
    # 同时观察形成中的下一根，跨日预热最多保留两个常规交易日的收线。
    closes = []
    for offset in range((day - start).days + 1):
        date = start + timedelta(days=offset)
        closes.extend(t for t in _closes(date, at, cal) if t <= at + period)
    return closes[-96:]


class TencentTrackingCollector:
    def __init__(self, *, now=None, collect=collect_five_minute_closes):
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.collect = collect
        self.lock = Lock()
        self.last = {}

    def poll(self, symbols):
        with self.lock:
            at = self.now()
            self.last = {s: seen for s, seen in self.last.items() if s in symbols}
            due = sorted(s for s in set(symbols) if s not in self.last or at - self.last[s] >= timedelta(seconds=15))
            if not due:
                return
            runtime = get_thesis_ledger_runtime()
            # 只采当前生效的腾讯主路由。其余沪深名单沿用各自已选资料。
            policy = runtime.store.effective_policy_v3()
            if not policy or not policy["enabled"]:
                return
            route = next((r for r in policy["routes"] if r["key"] == KEY), None)
            if not route or not route["targets"] or not all(
                route["targets"][0].get(key) == value for key, value in TARGET.items()
            ):
                return
            labels = _labels(at)
            if not labels:
                return
            start, end = labels[0].date().isoformat(), at.astimezone(ZONE).date().isoformat()
            error = None
            for s in due:
                control = BarCacheRequest(contractVersion=1, consumer="thesis-ledger", requestId="tencent-screening",
                                          purpose="interactive-chart", capability="MINUTE_BAR", symbol=s,
                                          routeKey=KEY, routeTarget=TARGET, start=start, end=end)
                try:
                    with stable_bar_cache_facts(runtime, control) as facts:
                        if facts["ready"]:
                            self.last[s] = at
                            self.collect(MinuteRequest(symbol=s, instrument_type="STOCK", start=start, end=end,
                                                       timeframe="5m"), ReadContext(adapter=None), labels=labels)
                except Exception as exc:
                    error = exc
            if error:
                raise error
