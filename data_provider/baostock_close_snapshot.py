"""读取单个证券类型的 BaoStock 沪深收盘截面。"""

import re
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal

_METHODS = {
    "STOCK": "query_daily_history_k_AStock",
    "ETF": "query_daily_history_k_ETF",
}
_NUMBERS = {
    "close": "close",
    "previousClose": "preclose",
    "volume": "volume",
    "amount": "amount",
    "pctChange": "pctChg",
    "turnoverRatePct": "turn",
}
_STATUS = {"1": "normal", "0": "suspended", "": "unknown"}
_FIELDS = {"date", "code", "adjustflag", "tradestatus", *_NUMBERS.values()}
_MAX_ROWS = 12_000


def _decimal(value: str, *, signed: bool) -> Decimal | None:
    if value == "":
        return None
    if len(value) > 40 or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("BaoStock 数值格式无效")
    result = Decimal(value)
    if not signed and result < 0:
        raise ValueError("BaoStock 无符号字段返回了负数")
    return result


def _normalize(row: dict[str, str], symbol: str) -> tuple[dict, bool]:
    numbers = {key: _decimal(row[field], signed=key == "pctChange") for key, field in _NUMBERS.items()}
    status = _STATUS[row["tradestatus"]]
    has_trade = status == "normal" and all(
        numbers[field] is not None and numbers[field] > 0 for field in ("volume", "amount")
    )
    comparable_prices = all(
        numbers[field] is not None and numbers[field] > 0 for field in ("close", "previousClose")
    )
    return {
        "symbol": symbol,
        "tradingStatus": status,
        "hasTrade": has_trade,
        **{key: row[field] or None for key, field in _NUMBERS.items()},
    }, comparable_prices


def read_close_snapshot(adapter, day: str, asset_type: str) -> dict:
    method = _METHODS[asset_type]
    items = []
    exchanges = dict.fromkeys(("SH", "SZ"), 0)
    eligible = dict.fromkeys(("pctChange", "amount", "turnoverRatePct"), 0)
    statuses: Counter[str] = Counter()
    symbols = set()
    traded = 0
    excluded = 0
    with adapter._baostock_session() as sdk:
        query = getattr(sdk, method, None)
        if query is None:
            raise RuntimeError("当前 BaoStock SDK 缺少公开批量行情接口")
        response = query(date=day)
        if response.error_code != "0":
            raise RuntimeError("BaoStock 批量行情暂不可用")
        fields = list(response.fields)
        if len(set(fields)) != len(fields) or not _FIELDS.issubset(fields):
            raise ValueError("BaoStock 批量行情字段不完整")
        # 两个接口返回单批数据。通用 next() 遇到恰好 2000 条会误走分页。
        rows = response.data
        if not isinstance(rows, list) or len(rows) > _MAX_ROWS:
            raise ValueError("BaoStock 批量行情结构无效或超过容量")
        for values in rows:
            if not isinstance(values, list) or len(values) != len(fields) or not all(
                isinstance(value, str) for value in values
            ):
                raise ValueError("BaoStock 批量行情行格式无效")
            row = dict(zip(fields, values))
            identity = re.fullmatch(r"(sh|sz|bj)\.([0-9]{6})", row["code"])
            if not identity or row["date"] != day or row["adjustflag"] != "3":
                raise ValueError("BaoStock 批量行情身份、交易日或复权口径不一致")
            exchange, code = identity.groups()
            symbol = f"{code}.{exchange.upper()}"
            if symbol in symbols:
                raise ValueError("BaoStock 批量行情出现重复证券")
            symbols.add(symbol)
            if exchange == "bj":
                excluded += 1
                continue

            item, comparable_prices = _normalize(row, symbol)
            items.append(item)
            exchanges[exchange.upper()] += 1
            statuses[item["tradingStatus"]] += 1
            if item["hasTrade"]:
                traded += 1
                eligible["amount"] += 1
                eligible["pctChange"] += comparable_prices and item["pctChange"] is not None
                eligible["turnoverRatePct"] += item["turnoverRatePct"] is not None

        if not items:
            raise RuntimeError("BaoStock 尚无指定交易日和类型的沪深行情")
        observed_at = datetime.now(timezone.utc).isoformat()

    return {
        "source": {
            "providerId": "baostock",
            "dataset": method,
            "observedAt": observed_at,
            "publishedAt": None,
        },
        "coverage": {
            "scope": "source_only",
            "sourceRows": len(symbols),
            "byExchange": exchanges,
            "excludedOutsideScope": excluded,
            "traded": traded,
            "suspended": statuses["suspended"],
            "unknownStatus": statuses["unknown"],
            "eligibleByField": eligible,
        },
        "items": items,
    }
