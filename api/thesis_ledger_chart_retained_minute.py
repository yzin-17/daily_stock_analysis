"""沿已选分钟路由输出判断时刻可见的收线，复用图表响应合同。"""

from datetime import date, datetime, time, timezone
import os
import re
from zoneinfo import ZoneInfo

from psycopg import Error as PostgresError

from api.thesis_ledger import _bar_series_fingerprint
from api.thesis_ledger_market_errors import market_data_error_v3
from api.thesis_ledger_source_basis import native_source_basis
from src.data.minute_postgres import read_routed_window
from src.data.tencent_minute_postgres import read_as_of
from src.services.thesis_ledger_bar_cache_contract import BarCacheRequest
from src.services.thesis_ledger_bar_cache_context_v3 import stable_bar_cache_facts
from src.services.thesis_ledger_cache_context_v3 import CacheContextError
from src.services.thesis_ledger_minute_contract_v1 import MARKET_TIMEZONES


def screening_clock(value, request_id):
    if (isinstance(value, str) and len(value) <= 1050 and not value.endswith("-00:00")
            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value)):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    market_data_error_v3("invalid_request", 422, request_id)


def retained_minute_chart(runtime, request, as_of, history=None):
    request_id, key = request["requestId"], request["routeKey"]
    if not os.environ.get("DSA_POSTGRES_PASSWORD"):
        # 这个部署尚未开启专库，消费方可沿用其既有交互读取与缓存。
        market_data_error_v3("unsupported_capability", 501, request_id)
    control = BarCacheRequest.model_validate({**request, "purpose": "interactive-chart",
                                              "consumer": "thesis-ledger", "capability": "MINUTE_BAR"})
    zone = ZoneInfo(MARKET_TIMEZONES[key["market"]])
    start = datetime.combine(date.fromisoformat(request["start"]), time.min, tzinfo=zone)
    end = datetime.combine(date.fromisoformat(request["end"]), time.max, tzinfo=zone)
    try:
        with stable_bar_cache_facts(runtime, control) as facts:
            if not facts["ready"]:
                market_data_error_v3("permission_denied", 403, request_id)
            if (key["market"], key["assetType"], key["timeframe"], key["adjustment"],
                request["routeTarget"]["providerId"], request["routeTarget"]["upstreamSource"]) == (
                    "CN", "STOCK", "5m", "none", "tencent", "tencent"):
                return confirmed_tencent_chart(request, start, end, as_of, facts["policyRevision"])
            if history:
                from api.thesis_ledger_minute_history import fill_history
                fill_history(runtime, request, history, control)
            rows = read_routed_window(request, start, end, as_of=as_of)
            if not rows:
                market_data_error_v3("insufficient_coverage", 422, request_id)
            if len(rows) > 100_000:
                market_data_error_v3("invalid_request", 422, request_id)
            return project_retained_window(request, rows, facts["policyRevision"])
    except CacheContextError as error:
        if error.code == "invalid_response":
            market_data_error_v3("invalid_response", 502, request_id)
        market_data_error_v3("upstream_failure", 503, request_id)
    except PostgresError:
        market_data_error_v3("upstream_failure", 503, request_id)


def project_retained_window(request, rows, policy_revision):
    first = rows[0]
    basis = {k: v for k, v in first["source_price_basis"].items() if k not in ("observedAt", "revision")}
    convention = first["timestamp_convention"]
    points = []
    for row in rows:
        if (row["series"]["exchange"] != first["series"]["exchange"] or row["timestamp_convention"] != convention
                or {k: v for k, v in row["source_price_basis"].items() if k not in ("observedAt", "revision")} != basis):
            market_data_error_v3("invalid_response", 502, request["requestId"])
        points.append({
            "timestamp": row["source_label"], "availableAt": row["available_at"].astimezone(timezone.utc).isoformat(),
            "completionStatus": row["completion_status"],
            **{k: row[k] for k in ("open", "high", "low", "close", "volume", "amount")},
        })
    fingerprint = _bar_series_fingerprint(points, {
        "symbol": request["symbol"], **request["routeKey"],
        **({"fieldUnits": basis["fieldUnits"]} if "fieldUnits" in basis else {}),
    })
    observed_at = max(datetime.fromisoformat(row["source_price_basis"]["observedAt"]) for row in rows)
    source_basis = {**basis, "observedAt": observed_at.astimezone(timezone.utc).isoformat(),
                    "revision": {"origin": "local-observation", "contentHash": fingerprint}}
    return retained_chart_response(request, points, convention, source_basis, fingerprint, policy_revision)


def retained_chart_response(request, points, convention, source_basis, fingerprint, policy_revision):
    return {
        **{k: request[k] for k in ("contractVersion", "requestId", "symbol", "routeKey")}, "purpose": "interactive-chart",
        "session": "regular", "timestampConvention": convention, "bars": points,
        "coverage": {"requestedStart": request["start"], "requestedEnd": request["end"],
                     "actualStart": points[0]["timestamp"], "actualEnd": points[-1]["timestamp"],
                     "hasMoreBefore": False, "latestCompleteTradingDate": None},
        "sourcePriceBasis": source_basis,
        "provenance": {**request["routeTarget"], "effectivePolicyRevision": policy_revision},
        "inputFingerprint": fingerprint,
    }


def confirmed_tencent_chart(request, start, end, as_of, revision):
    if not request["symbol"].endswith((".SH", ".SZ")):
        market_data_error_v3("insufficient_coverage", 422, request["requestId"])
    rows = read_as_of(request["symbol"], start, end, as_of=as_of)
    zone = ZoneInfo(MARKET_TIMEZONES["CN"])
    points = []
    for r in rows:
        if r["confirmed_at"] is None:
            continue
        points.append(dict(timestamp=r["closed_at"].astimezone(zone).isoformat(),
                           availableAt=r["confirmed_at"].astimezone(timezone.utc).isoformat(),
                           completionStatus="complete", **dict(zip(("open", "high", "low", "close"), r["ohlc"])),
                           volume=None, amount=None))
    if not points:
        market_data_error_v3("insufficient_coverage", 422, request["requestId"])
    fingerprint = _bar_series_fingerprint(points, {"symbol": request["symbol"], **request["routeKey"]})
    observed = max(r["confirmed_at"] for r in rows if r["confirmed_at"]).astimezone(timezone.utc).isoformat()
    basis = native_source_basis("none", "dsa-tencent-five-minute-confirmed-v1", fingerprint, observed, {})
    return retained_chart_response(request, points, "interval-end", basis, fingerprint, revision)
