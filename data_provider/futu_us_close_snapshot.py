"""以富途美股常规收盘快照提供四榜输入与分类覆盖。"""

from datetime import datetime, timezone
from decimal import Decimal

from .futu_hk_close_snapshot import _batches, _listing_date, _nonnegative, _read_batch, _records, _text
from .futu_market import FutuMarketError
from .nasdaq_close_reference import US_ZONE

US_LISTED_EXCHANGES = {"US_NASDAQ", "US_NYSE", "US_AMEX"}
OUTSIDE_REGULAR_SESSION = {
    "CLOSED", "REST", "WAITING_OPEN", "PRE_MARKET_BEGIN", "PRE_MARKET_END",
    "AFTER_HOURS_BEGIN", "AFTER_HOURS_END", "OVERNIGHT", "NIGHT_OPEN", "NIGHT", "NIGHT_END",
}
REGULAR_MARKET_STATES = {"MORNING", "AFTERNOON"}
TURNOVER_FIELDS = {
    "STOCK": ("equity_valid", "outstanding_shares"),
    "ETF": ("trust_valid", "trust_outstanding_units"),
}


def _market_state(context, sdk, *, intraday=False):
    status, result = context.get_global_state()
    state = result.get("market_us") if status == sdk.RET_OK and isinstance(result, dict) else None
    if state not in (REGULAR_MARKET_STATES if intraday else OUTSIDE_REGULAR_SESSION):
        message = ("富途美股盘中快照须在常规交易时段读取" if intraday
                   else "富途美股快照须在常规交易时段结束后读取")
        raise FutuMarketError("window_unavailable", message)
    return state


def _read_catalogs(context, sdk):
    catalogs = {}
    for kind in TURNOVER_FIELDS:
        rows = _records(*context.get_stock_basicinfo(sdk.Market.US, stock_type=getattr(sdk.SecurityType, kind)),
                        sdk, "美股证券目录")
        catalog = {}
        for row in rows:
            if (row.get("delisting") is not False or row.get("exchange_type") not in US_LISTED_EXCHANGES
                    or not str(row.get("code", "")).startswith("US.")):
                continue
            if row["code"] in catalog or row.get("stock_type") != kind:
                raise FutuMarketError("invalid_response", "富途美股目录类型无效或含重复代码")
            catalog[row["code"]] = _listing_date(row.get("listing_date"))
        if not catalog:
            raise FutuMarketError("insufficient_coverage", "富途美股证券目录暂不可用")
        catalogs[kind] = catalog
    return catalogs


def _match_listings(catalogs, references, asset_type, day):
    matched, future, missing, conflicts = {}, [], [], []
    other_type = "ETF" if asset_type == "STOCK" else "STOCK"
    expected, other = catalogs[asset_type], catalogs[other_type]
    for symbol, aliases in references.items():
        codes = ["US." + alias for alias in aliases]
        code = next((candidate for candidate in codes if candidate in expected), None)
        other_code = next((candidate for candidate in codes if candidate in other), None)
        if other_code:
            conflicts.append({"symbol": symbol, "futuCode": other_code,
                              "futuAssetType": other_type if not code else None,
                              "reason": "catalog_type" if not code else "overlapping_catalogs"})
        elif not code:
            missing.append(symbol)
        elif expected[code] and expected[code] > day:
            future.append(symbol)
        elif code in matched:
            raise FutuMarketError("invalid_response", "多个美国挂牌代码匹配到同一富途标的")
        else:
            matched[code] = (symbol, expected[code])
    return matched, future, missing, conflicts


def _classify_listings(context, sdk, references, asset_type, day):
    return _match_listings(_read_catalogs(context, sdk), references, asset_type, day)


def _source_time(value):
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None and " " in value:
            return timestamp.replace(tzinfo=US_ZONE)
    except (TypeError, ValueError):
        pass
    return None


def _trading_status(timestamp, quote, market_open, market_close, observed_at):
    if timestamp is None:
        return "unknown"
    if timestamp.date() > market_close.date() or timestamp > observed_at:
        raise FutuMarketError("window_unavailable", "富途美股最新快照晚于指定交易日或观察时刻")
    if timestamp.date() < market_close.date():
        return "stale"
    if not market_open <= timestamp <= market_close:
        return "outside_regular_session"
    if quote.get("suspension") is True:
        return "suspended"
    return "normal" if quote.get("suspension") is False else "unknown"


def _read_item(symbol, code, listing, quote, asset_type, market_open, market_close, observed_at):
    timestamp = _source_time(quote.get("update_time"))
    status = _trading_status(timestamp, quote, market_open, market_close, observed_at)
    in_session = timestamp is not None and market_open <= timestamp <= market_close
    quoted_listing = _listing_date(quote.get("listing_date"))
    trade_day = market_close.date()
    first_day = trade_day in (listing, quoted_listing)
    listing_date = trade_day if first_day else listing or quoted_listing
    close, previous, volume, amount = (
        _nonnegative(quote.get(field)) if in_session else None
        for field in ("last_price", "prev_close_price", "volume", "turnover")
    )
    previous = previous if not first_day and previous else None
    traded = status == "normal" and bool(close and volume and amount)
    change = (close / previous - 1) * 100 if traded and previous else None
    valid_flag, denominator_field = TURNOVER_FIELDS[asset_type]
    denominator = _nonnegative(quote.get(denominator_field)) if in_session else None
    denominator = denominator if quote.get(valid_flag) is True and denominator else None
    turnover_status = None
    if traded and denominator is None:
        turnover_status = "missing_denominator"
    elif traded and asset_type == "ETF" and denominator == Decimal(1):
        turnover_status = "placeholder_denominator"
    rate = _nonnegative(quote.get("turnover_rate")) if traded and turnover_status is None else None
    if traded and rate is None and turnover_status is None:
        turnover_status = "missing_rate"
    return {
        "symbol": symbol, "futuCode": code, "listingDate": listing_date,
        "providerTimestamp": timestamp.isoformat() if timestamp else None,
        "tradingStatus": status, "hasTrade": traded, "close": _text(close), "previousClose": _text(previous),
        "volume": _text(volume), "amount": _text(amount), "pctChange": _text(change), "turnoverRatePct": _text(rate),
        "turnoverDenominator": _text(denominator) if turnover_status != "placeholder_denominator" else None,
        "turnoverUnavailableReason": turnover_status, "currency": "USD",
    }


def _pool_result(pool, quotes, asset_type, market_open, market_close, observed_at, *, batch_observations=None):
    matched, future, missing, conflicts = pool
    items = []
    valid, _ = TURNOVER_FIELDS[asset_type]
    opposite = "ETF" if asset_type == "STOCK" else "STOCK"
    other_valid, _ = TURNOVER_FIELDS[opposite]
    for code, quote in sorted(quotes.items()):
        symbol, listing = matched[code]
        if quote.get(valid) is not True or quote.get(other_valid) is True:
            conflicts.append({"symbol": symbol, "futuCode": code, "reason": "snapshot_type",
                              "futuAssetType": opposite if quote.get(other_valid) is True else None})
            continue
        observed = batch_observations[code] if batch_observations is not None else observed_at
        item = _read_item(symbol, code, listing, quote, asset_type, market_open, market_close, observed)
        listing = item["listingDate"]
        if listing and listing > market_close.date():
            future.append(symbol)
            continue
        item["listingDate"] = listing.isoformat() if listing else None
        if batch_observations is not None:
            item["lastPrice"] = item.pop("close")
            item["batchObservedAt"] = observed.isoformat()
            if asset_type == "ETF":
                item["turnoverRatePct"] = None
                item["turnoverDenominator"] = None
                if item["hasTrade"] and item["turnoverUnavailableReason"] is None:
                    item["turnoverUnavailableReason"] = "denominator_date_unverified"
        items.append(item)
    return {
        "items": items, "sourceRows": len(quotes), "listedAfterTradeDate": sorted(future), "missingFromFutuCatalog": sorted(missing),
        "missingFromSnapshot": sorted(matched[code][0] for code in matched.keys() - quotes.keys()),
        "classificationDifferences": sorted(conflicts, key=lambda conflict: conflict["symbol"]),
    }


def read_futu_us_close_snapshot(sdk, host, port, references, asset_type, market_open, market_close, *,
                                clock=lambda: datetime.now(timezone.utc)):
    context = sdk.OpenQuoteContext(host=host, port=port)
    try:
        started_at = clock()
        _market_state(context, sdk)
        pool = _classify_listings(context, sdk, references, asset_type, market_close.date())
        batches = _batches(pool[0])
        quotes = {}
        for batch in batches:
            _read_batch(context, sdk, batch, quotes, market_name="美股")
        state = _market_state(context, sdk)
        observed_at = clock()
        result = _pool_result(pool, quotes, asset_type, market_open, market_close, observed_at)
        if not any(item["hasTrade"] for item in result["items"]):
            raise FutuMarketError("window_unavailable", "富途美股最新快照没有指定常规交易日的有效成交")
        return {
            "source": {"providerId": "futu", "dataset": "get_market_snapshot", "marketState": state,
                       "startedAt": started_at.isoformat(), "observedAt": observed_at.isoformat(),
                       "publishedAt": None, "batches": len(batches)},
            **result,
        }
    finally:
        context.close()
