"""沿用当日停牌来源并读取东财单标开盘价及精确涨跌停。"""

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests

from .thesis_ledger_current_trading import current_trading, _fetch

_CN = ZoneInfo("Asia/Shanghai")
_WINDOW = timedelta(minutes=5)
_QUOTE_URL = "https://push2.eastmoney.com/api/qt/stock/get"


def opening_instant_valid(open_at, now):
    if open_at.utcoffset() is None or not timedelta(0) <= now - open_at < _WINDOW:
        return False
    return open_at.astimezone(_CN).time() == time(9, 30)


def _positive(value):
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("开盘价或涨跌停价格无效")
    return number


def read_opening_quote(symbol, open_at, *, fetch=_fetch, clock=None):
    clock = clock or (lambda: datetime.now(timezone.utc))
    unavailable = lambda reason: {"status": "unavailable", "reason": reason}
    code = symbol.split(".")[0]
    try:
        reference, raw = fetch(_QUOTE_URL, {
            "secid": f"1.{code}", "fltt": "2", "fields": "f46,f51,f52,f57,f86",
        })
        observed = clock()
        response = json.loads(raw)
        data = response["data"]
        if response["rc"] != 0 or data["f57"] != code or type(data["f86"]) is not int:
            return unavailable("opening_price_unavailable")
        timestamp = datetime.fromtimestamp(data["f86"], timezone.utc)
        if not opening_instant_valid(open_at, observed) or not open_at <= timestamp <= observed:
            return unavailable("opening_price_unavailable")
        price = _positive(data["f46"])
    except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError, OSError, InvalidOperation):
        return unavailable("opening_price_unavailable")
    try:
        upper, lower = _positive(data["f51"]), _positive(data["f52"])
        if not lower <= price <= upper or lower >= upper:
            return unavailable("price_limit_unknown")
    except (ValueError, KeyError, TypeError, InvalidOperation):
        return unavailable("price_limit_unknown")
    return {"status": "available", "price": str(price), "upperLimit": str(upper), "lowerLimit": str(lower),
            "marketTime": timestamp.isoformat(), "observedAt": observed.isoformat(),
            "provider": "akshare", "upstreamSource": "eastmoney", "reference": reference,
            "responseSha256": sha256(raw).hexdigest()}


def read_sse_stock_opening(symbol, open_at, targets, *, status_reader=current_trading, quote_reader=read_opening_quote):
    status = status_reader(symbol, "STOCK", effective_at=open_at)
    price = {"status": "unavailable", "reason": "opening_price_unavailable"}
    if status["state"] == "normal":
        target = next((item for item in targets if item[:2] == ("akshare", "eastmoney")), None)
        if target is None:
            price["reason"] = "opening_price_source_not_selected"
        else:
            price = quote_reader(symbol, open_at)
            if price["status"] == "available":
                price["routeIndex"] = target[2]
    return {"symbol": symbol, "openAt": open_at.isoformat(), "trading": status, "quote": price}
