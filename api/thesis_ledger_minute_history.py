"""筛选分钟窗口的历史补缺，所有调用共享专库的预算与退避状态。"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import groupby
import logging
import os
from zoneinfo import ZoneInfo

from api.thesis_ledger_chart_retained_minute import screening_clock
from api.thesis_ledger_market_errors import market_data_error_v3
from api.thesis_ledger_minute_collection import KEY, _closes, _increment
from data_provider.exact_daily_contract import ExactDailyError
from data_provider.futu_history import history_quota, read_futu_history
from data_provider.futu_lot_size import validate_opend_endpoint
from data_provider.futu_market import FutuMarketError, futu_security
from src.data.minute_postgres import connect, minute_exchange, read_routed_window, write_window
from src.services.thesis_ledger_dependency_facts import calendar_fact
from src.services.thesis_ledger_minute_contract_v1 import MARKET_TIMEZONES
from src.services.thesis_ledger_bar_cache_context_v3 import stable_bar_cache_facts
from src.services.thesis_ledger_market_errors_v3 import market_runtime_error
from src.services.thesis_ledger_multimarket_calendar import multimarket_calendar_fact


logger = logging.getLogger(__name__)


def _now():
    return datetime.now(timezone.utc)


def parse_history(value, request):
    rid = request["requestId"]
    if ("screeningAsOf" not in request or not isinstance(value, dict)
            or set(value) != {"firstClose", "lastClose", "useConfiguredBudget"}
            or type(value["useConfiguredBudget"]) is not bool):
        market_data_error_v3("invalid_request", 422, rid)
    first, last = (screening_clock(value[k], rid) for k in ("firstClose", "lastClose"))
    if not first <= last <= request["screeningAsOf"]:
        market_data_error_v3("invalid_request", 422, rid)
    return first, last, value["useConfiguredBudget"]


def _missing(request, expected):
    rows = read_routed_window(request, expected[0], expected[-1], as_of=_now())
    known = {row["closed_at"] for row in rows}
    return [list(group) for missing, group in groupby(expected, key=lambda t: t not in known) if missing]


def _connection(runtime):
    import futu
    values = runtime.store.provider_credential_snapshot("futu").values
    host, port = validate_opend_endpoint(values.get("host"), values.get("port"))
    ctx = futu.OpenQuoteContext(host=host, port=port, is_async_connect=True)
    ctx.set_sync_query_connect_timeout(4)
    return futu, ctx


def _admit(db, sdk, ctx, code, use_budget, login):
    owned, remaining = history_quota(sdk, ctx)
    if code in owned:
        return
    try:
        budget = int(os.environ.get("DSA_MINUTE_HISTORY_NEW_SYMBOL_BUDGET", "0")) if use_budget else 0
    except ValueError:
        budget = 0
    if remaining == 0 or budget <= 0:
        raise ExactDailyError("quota_unavailable", "没有可用的新增历史名额")
    account = sha256(str(login).encode()).hexdigest()
    reservations = db.execute("""
        SELECT symbol FROM minute_history_reservations WHERE account_key = %s
            AND reserved_at > clock_timestamp() - interval '168 hours'
    """, (account,)).fetchall()
    booked = {row["symbol"] for row in reservations}
    if code not in booked and len(booked) >= budget:
        raise ExactDailyError("quota_unavailable", "新增证券预算已用完")
    # 使用独立提交，远端成功但连接中断时仍能对账。七日按实际新占时刻计算。
    db.execute("""
        INSERT INTO minute_history_reservations VALUES (%s, %s, clock_timestamp())
        ON CONFLICT (account_key, symbol) DO UPDATE SET reserved_at = EXCLUDED.reserved_at
    """, (account, code))


def _collect(db, runtime, request, control, expected, use_budget, exchange):
    # 会话级锁在连接关闭时释放。锁内重读合并跨进程、跨规则的重叠缺段。
    db.autocommit = True
    db.execute("SELECT pg_advisory_lock(hashtext('dsa_futu_history_scheduler'))")
    gaps = _missing(request, expected)
    if not gaps:
        return
    if db.execute("""SELECT 1 FROM minute_history_backoff
                     WHERE provider = 'futu' AND retry_at > clock_timestamp()""").fetchone():
        raise ExactDailyError("rate_limited", "历史请求等待限频恢复")
    sdk, ctx = _connection(runtime)
    with closing(ctx):
        code = futu_security(request["symbol"])[0]

        session = None

        def before_history(cursor):
            nonlocal session
            if cursor is None:
                session = (ctx.get_login_user_id(), ctx.get_sync_conn_id())
                if not all(session):
                    raise ExactDailyError("authentication_failed", "富途登录账户不可用")
                _admit(db, sdk, ctx, code, use_budget, session[0])
            if session != (ctx.get_login_user_id(), ctx.get_sync_conn_id()):
                raise ExactDailyError("upstream_failure", "分页期间富途连接已更换")
            logger.info("minute_history_page requestId=%s symbol=%s first=%s last=%s continuation=%s",
                        request["requestId"], code, bounds[0], bounds[1], cursor is not None)

        for gap in gaps:
            with stable_bar_cache_facts(runtime, control) as facts:
                if not facts["ready"]:
                    raise ExactDailyError("permission_denied", "当前分钟来源不可用")
                bounds = [t.strftime("%Y-%m-%d %H:%M:%S") for t in (gap[0], gap[-1])]
                query = {"symbol": request["symbol"], "instrumentType": "STOCK", "adjustment": "none",
                         "start": bounds[0][:10], "end": bounds[1][:10]}
                raw, _ = read_futu_history(
                    sdk, None, None, query, timeframe="5m", context=ctx, close_interval=bounds,
                    before_history=before_history,
                )
                window = _increment(raw, request["symbol"], _now(), gap, facts["policyRevision"], request)
            if window:
                write_window(window, exchange=exchange, changes_only=True)


def fill_history(runtime, request, history, control):
    target = request["routeTarget"]
    key = request["routeKey"]
    exchange = minute_exchange(request["symbol"])
    market = {"XHKG": "HK", "XSHG": "CN", "XSHE": "CN"}.get(exchange)
    if (market is None or key != {**KEY, "market": market}
            or (target["providerId"], target["upstreamSource"]) != ("futu", "futu")):
        return
    first, last, use_budget = history
    zone = ZoneInfo(MARKET_TIMEZONES[market])
    first, last = first.astimezone(zone), last.astimezone(zone)
    rid = request["requestId"]
    if not request["start"] <= first.date().isoformat() <= last.date().isoformat() <= request["end"]:
        market_data_error_v3("invalid_request", 422, rid)
    now = _now()
    if market == "CN":
        calendar = calendar_fact(first.date(), last.date(), now)
    else:
        calendar = multimarket_calendar_fact("HK", first.date(), last.date(), now)
    if not calendar:
        market_data_error_v3("insufficient_coverage", 422, rid)
    expected = []
    day = first.date()
    while day <= last.date():
        expected.extend(t for t in _closes(day, now, calendar) if first <= t <= min(last, now))
        day += timedelta(days=1)
    if not expected or not _missing(request, expected):
        return
    with connect() as db:
        try:
            _collect(db, runtime, request, control, expected, use_budget, exchange)
        except (ExactDailyError, FutuMarketError, ConnectionError, TimeoutError) as error:
            code, status = market_runtime_error(error)
            if code == "rate_limited":
                db.execute("""INSERT INTO minute_history_backoff VALUES ('futu', clock_timestamp() + interval '30 seconds')
                              ON CONFLICT (provider) DO UPDATE SET retry_at = EXCLUDED.retry_at
                              WHERE minute_history_backoff.retry_at <= clock_timestamp()""")
            market_data_error_v3(code, status, rid)
