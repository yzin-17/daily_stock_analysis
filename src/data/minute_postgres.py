"""已收线的原生分钟行情及其按观察时点可复现的版本。"""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
import re
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from src.services.thesis_ledger_minute_contract_v1 import MARKET_TIMEZONES, TIMEFRAMES, minute_market


def connect():
    """只使用分配给 DSA 的数据库及应用账号。"""
    settings = {key: os.environ.get("DSA_POSTGRES_" + name) for key, name in (
        ("host", "HOST"), ("port", "PORT"), ("dbname", "DB"), ("user", "USER"), ("password", "PASSWORD")
    )}
    if not all(settings.values()):
        raise psycopg.OperationalError("DSA 专库连接配置不完整")
    return psycopg.connect(**settings, connect_timeout=8, row_factory=dict_row)


def _time(value):
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("分钟时刻必须带时区")
    return stamp


@dataclass(frozen=True)
class MinuteSeries:
    market: str
    exchange: str
    symbol: str
    asset_type: str
    timeframe: str
    adjustment: str
    method: str
    provider_id: str
    upstream_source: str
    session: str

    def __post_init__(self):
        if (minute_market(self.symbol) != self.market or not self.exchange
                or self.asset_type not in ("STOCK", "ETF") or self.timeframe not in TIMEFRAMES
                or (self.adjustment, self.method, self.session) != ("none", "provider-native", "regular")
                or not self.provider_id or not self.upstream_source):
            raise ValueError("分钟来源、证券或价格口径不匹配")

    @classmethod
    def from_response(cls, window, *, exchange):
        key, basis, origin = window["routeKey"], window["sourcePriceBasis"], window["provenance"]
        if (key["kind"], key["capability"], key["adjustment"]) != ("bar", "MINUTE_BAR", basis["adjustment"]):
            raise ValueError("行情响应与分钟路由不匹配")
        return cls(key["market"], exchange, window["symbol"], key["assetType"], key["timeframe"],
                   basis["adjustment"], basis["method"], origin["providerId"], origin["upstreamSource"],
                   window["session"])


_PRICE_FIELDS = ("open", "high", "low", "close", "volume", "amount")


def _number(value, nullable):
    if value is None and nullable:
        return None
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("分钟数值必须有限")
    return number


def _decimal_text(value):
    if value is None:
        return None
    if not value:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _rows(window, series):
    convention, basis = window["timestampConvention"], window["sourcePriceBasis"]
    if convention not in ("interval-start", "interval-end"):
        raise ValueError("分钟来源缺少可确定收线的时间标签")
    fingerprint = window["inputFingerprint"]
    basis_observed_at = _time(basis.get("observedAt"))
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("分钟响应缺少可追溯的输入指纹")
    period = timedelta(minutes=int(series.timeframe[:-1]))
    zone = ZoneInfo(MARKET_TIMEZONES[series.market])
    identity = Jsonb(asdict(series))
    # 观察时刻和整窗修订是观察的属性。单位或价格定义变化则产生新事实。
    basis_definition = {k: v for k, v in basis.items() if k not in ("revision", "observedAt")}
    facts, observations = [], []
    for point in window["bars"]:
        if point["completionStatus"] != "complete":
            continue
        label, available = _time(point["timestamp"]), _time(point["availableAt"])
        closed = label + period if convention == "interval-start" else label
        if label.second or label.microsecond or closed > available:
            raise ValueError("已收线的分钟必须对齐整分钟，且收线不晚于实际可见")
        if available > basis_observed_at:
            raise ValueError("分钟可见时刻晚于此次来源观测")
        values = [_number(point[k], k in ("volume", "amount")) for k in _PRICE_FIELDS]
        content = [label.astimezone(timezone.utc).isoformat(), convention,
                   [_decimal_text(v) for v in values], basis_definition]
        digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        facts.append((identity, closed, digest, closed.astimezone(zone).date(), point["timestamp"],
                      convention, *values, point["completionStatus"]))
        observations.append((identity, closed, available, digest, fingerprint, Jsonb(basis), Jsonb(window["provenance"])))
    return facts, observations


def _changed_rows(cursor, facts, observations):
    # 在同一来源写锁内比较该次到达前的最后版本。重推等值跳过，A→B→A 仍写回 A。
    keep = cursor.execute("""
        SELECT i.n FROM unnest(%s::timestamptz[], %s::timestamptz[], %s::text[])
            WITH ORDINALITY AS i(closed_at, available_at, digest, n)
        LEFT JOIN LATERAL (
            SELECT o.content_hash FROM minute_bar_observations o
            WHERE o.series = %s AND o.closed_at = i.closed_at AND o.available_at <= i.available_at
                AND (o.source_price_basis->>'observedAt')::timestamptz <= i.available_at
            ORDER BY o.available_at DESC LIMIT 1
        ) previous ON true
        WHERE previous.content_hash IS DISTINCT FROM i.digest ORDER BY i.n
    """, ([o[1] for o in observations], [o[2] for o in observations],
          [o[3] for o in observations], observations[0][0])).fetchall()
    indices = [row["n"] - 1 for row in keep]
    return [facts[i] for i in indices], [observations[i] for i in indices]


def write_window(window, *, exchange, changes_only=False):
    """在同一事务存入 DSA 分钟接口中已完成的行情和实际观察。"""
    series = MinuteSeries.from_response(window, exchange=exchange)
    facts, observations = _rows(window, series)
    if not facts:
        return 0
    with connect() as connection, connection.cursor() as cursor:
        # 按来源串行写入重叠窗口，使重复观察与并发冲突在同一事务内可核对。
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (json.dumps(asdict(series), sort_keys=True),))
        if changes_only:
            facts, observations = _changed_rows(cursor, facts, observations)
            if not observations:
                return 0
        cursor.executemany("""
            INSERT INTO minute_bar_facts (series, closed_at, content_hash, trading_date, source_label,
                timestamp_convention, open, high, low, close, volume, amount, completion_status)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
        """, facts)
        cursor.executemany("""
            INSERT INTO minute_bar_observations (series, closed_at, available_at, content_hash,
                input_fingerprint, source_price_basis, provenance) VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (series, closed_at, available_at) DO NOTHING
        """, observations)
        inserted = cursor.rowcount
        if inserted != len(observations):
            _, closes, available, hashes, *_ = zip(*observations)
            conflict = cursor.execute("""
                SELECT 1 FROM unnest(%s::timestamptz[], %s::timestamptz[], %s::text[])
                    AS incoming(closed_at, available_at, digest)
                JOIN minute_bar_observations o USING (closed_at, available_at)
                WHERE o.series = %s AND o.content_hash <> incoming.digest LIMIT 1
            """, (list(closes), list(available), list(hashes), observations[0][0])).fetchone()
            if conflict:
                raise ValueError("同一来源、收线和可见时刻出现冲突内容，整窗回滚")
    return inserted


def read_window(series: MinuteSeries, start: datetime, end: datetime, *, as_of: datetime):
    """按含首尾的收线区间和判断时点读取，每根返回当时版本的首次可见时刻。"""
    return _visible_window(asdict(series), start, end, as_of)


def minute_exchange(symbol):
    return {"HK": "XHKG", "SH": "XSHG", "SZ": "XSHE"}.get(symbol.rsplit(".", 1)[-1])


def read_routed_window(request, start, end, *, as_of):
    key, target, symbol = request["routeKey"], request["routeTarget"], request["symbol"]
    identity = {"symbol": symbol, "market": key["market"], "asset_type": key["assetType"],
                "timeframe": key["timeframe"], "adjustment": key["adjustment"], "method": "provider-native",
                "provider_id": target["providerId"], "upstream_source": target["upstreamSource"], "session": "regular"}
    # 区域后缀 US 可以对应多个上市地，只接受该窗口内交易所唯一的材料。
    exchange = minute_exchange(symbol)
    if exchange:
        identity["exchange"] = exchange
    return _visible_window(identity, start, end, as_of, limit=100_001)


def _visible_window(identity, start, end, as_of, *, limit=None):
    start, end, as_of = map(_time, (start, end, as_of))
    if start > end:
        raise ValueError("分钟读取的收线区间无效")
    routed = {k: v for k, v in identity.items() if k != "exchange"}
    with connect() as connection:
        return connection.execute("""
            WITH history AS (
                SELECT o.*, lag(content_hash) OVER (PARTITION BY series, closed_at ORDER BY available_at) AS previous
                FROM minute_bar_observations o
                WHERE (series - 'exchange') = %s AND series @> %s AND closed_at BETWEEN %s AND %s AND available_at <= %s
                    AND (source_price_basis->>'observedAt')::timestamptz <= %s
            ), visible AS (
                SELECT DISTINCT ON (series, closed_at) * FROM history WHERE content_hash IS DISTINCT FROM previous
                ORDER BY series, closed_at, available_at DESC
            )
            SELECT f.*, v.available_at, v.input_fingerprint, v.source_price_basis, v.provenance
            FROM visible v JOIN minute_bar_facts f USING (series, closed_at, content_hash)
            ORDER BY f.closed_at LIMIT %s
        """, (Jsonb(routed), Jsonb(identity), start, end, as_of, as_of, limit)).fetchall()
