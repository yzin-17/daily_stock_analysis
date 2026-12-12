"""腾讯沪深股票五分钟原生未复权价格的观察、确认与按时点读取。"""

from datetime import datetime
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

from src.data.minute_postgres import connect
from src.services.thesis_ledger_minute_contract_v1 import MinutePoint


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_PRICES = ("open", "high", "low", "close")


def _symbol(symbol):
    if not re.fullmatch(r"[0-9]{6}\.(SH|SZ)", symbol):
        raise ValueError("腾讯五分钟收线仅支持沪深股票")


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("收线与观察时刻必须带时区")
    return value


def _close(value):
    local = _aware(value).astimezone(_SHANGHAI)
    minutes = local.hour * 60 + local.minute
    if (local.second or local.microsecond or minutes % 5
            or not (570 < minutes <= 690 or 780 < minutes <= 900)):
        raise ValueError("收线标签须为沪深常规时段内的五分钟结束时刻")
    return local


# 对受影响的收线按真实观察时刻排序。旧回执后到时也能重建同一份历史。
_REBUILD = """
WITH observations AS (
    SELECT *, (ohlc IS NOT NULL AND latest_label > closed_at AND observed_at >= closed_at) AS eligible,
           min(observed_at) FILTER (WHERE ohlc IS NOT NULL) OVER seq AS first_seen
    FROM tencent_stock_five_minute_observations WHERE symbol = %s AND closed_at = ANY(%s)
    WINDOW seq AS (PARTITION BY closed_at ORDER BY observed_at)
), prices AS (
    SELECT closed_at, observed_at, ohlc IS DISTINCT FROM
           lag(ohlc) OVER (PARTITION BY closed_at ORDER BY observed_at) AS new_price
    FROM observations WHERE ohlc IS NOT NULL
), boundaries AS (
    SELECT o.*, sum(coalesce(p.new_price, false)::int) OVER seq AS price_version,
           (coalesce(p.new_price, false) OR eligible IS DISTINCT FROM lag(eligible) OVER seq) AS new_run
    FROM observations o LEFT JOIN prices p USING (closed_at, observed_at)
    WINDOW seq AS (PARTITION BY o.closed_at ORDER BY o.observed_at)
), runs AS (
    SELECT *, sum(new_run::int) OVER (PARTITION BY closed_at ORDER BY observed_at) AS run
    FROM boundaries
), comparisons AS (
    SELECT closed_at, observed_at, first_seen, price_version,
           CASE WHEN eligible THEN nth_value(observed_at, 2) OVER
               (PARTITION BY closed_at, run ORDER BY observed_at ROWS UNBOUNDED PRECEDING) END AS second_match
    FROM runs
), times AS (
    SELECT closed_at, observed_at, first_seen,
           min(second_match) OVER (PARTITION BY closed_at, price_version ORDER BY observed_at) AS confirmed
    FROM comparisons
)
UPDATE tencent_stock_five_minute_observations o
SET first_seen_at = t.first_seen, confirmed_at = t.confirmed FROM times t
WHERE o.symbol = %s AND (o.closed_at, o.observed_at) = (t.closed_at, t.observed_at)
AND (o.first_seen_at, o.confirmed_at) IS DISTINCT FROM (t.first_seen, t.confirmed)
"""


def record_observation(symbol: str, observed_at: datetime, latest_label: datetime | None,
                       points: dict[datetime, MinutePoint | None]) -> int:
    """一次独立响应中明确请求的标签。缺失用 None，重复交付复用原观察时刻。"""
    _symbol(symbol)
    _aware(observed_at)
    if latest_label is not None:
        _close(latest_label)
    incoming = {}
    for label, point in points.items():
        closed = _close(label)
        prices = None
        if point is not None:
            if (latest_label is None or datetime.fromisoformat(point.timestamp) != closed or closed > latest_label
                    or point.complete is not None):
                raise ValueError("腾讯原生观察的标签或完成状态不一致")
            prices = [Decimal(str(getattr(point, name))) for name in _PRICES]
        incoming[closed] = prices
    if not incoming:
        return 0
    with connect() as db, db.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("tencent-5m:" + symbol,))
        existing = cursor.execute("""
            SELECT closed_at, latest_label, ohlc FROM tencent_stock_five_minute_observations
            WHERE symbol = %s AND closed_at = ANY(%s) AND observed_at = %s
        """, (symbol, list(incoming), observed_at)).fetchall()
        for row in existing:
            if (row["latest_label"], row["ohlc"]) != (latest_label, incoming.pop(row["closed_at"])):
                raise ValueError("同一收线、观察时刻的腾讯回执冲突")
        if incoming:
            cursor.executemany("""
                INSERT INTO tencent_stock_five_minute_observations
                    (symbol, closed_at, observed_at, latest_label, ohlc) VALUES (%s,%s,%s,%s,%s)
            """, [(symbol, closed, observed_at, latest_label, prices) for closed, prices in incoming.items()])
            cursor.execute(_REBUILD, (symbol, list(incoming), symbol))
    return len(incoming)


def read_as_of(symbol: str, start: datetime, end: datetime, *, as_of: datetime):
    """返回指定判断时点已观察的标签。调用方对未返回的目标和 pending 均保留待更新。"""
    _symbol(symbol)
    if _aware(start) > _aware(end):
        raise ValueError("读取区间起点晚于终点")
    with connect() as db:
        return db.execute("""
            WITH latest AS (
                SELECT DISTINCT ON (closed_at) symbol, closed_at, first_seen_at, confirmed_at
                FROM tencent_stock_five_minute_observations
                WHERE symbol = %s AND closed_at BETWEEN %s AND %s AND observed_at <= %s
                ORDER BY closed_at, observed_at DESC
            )
            SELECT l.closed_at, l.first_seen_at, l.confirmed_at, c.ohlc,
                   CASE WHEN l.confirmed_at IS NULL THEN 'pending' ELSE 'confirmed' END AS status
            FROM latest l LEFT JOIN tencent_stock_five_minute_observations c
                ON (c.symbol,c.closed_at,c.observed_at) = (l.symbol,l.closed_at,l.confirmed_at)
            ORDER BY l.closed_at
        """, (symbol, start, end, _aware(as_of))).fetchall()


def read_close_as_of(symbol: str, closed_at: datetime, *, as_of: datetime):
    """以一个目标收线作判断，即使从未看到该标签也返回待更新。"""
    label = _close(closed_at)
    rows = read_as_of(symbol, label, label, as_of=as_of)
    if rows:
        return rows[0]
    return {"closed_at": label, "first_seen_at": None, "confirmed_at": None,
            "status": "pending", "ohlc": None}
