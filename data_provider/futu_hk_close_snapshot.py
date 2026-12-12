"""富途港股批量快照，按柜台保留四榜输入和源时钟。"""

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from itertools import zip_longest
from zoneinfo import ZoneInfo

from .futu_market import FutuMarketError

HK_ZONE = ZoneInfo("Asia/Hong_Kong")
SNAPSHOT_BATCH_SIZE = 400


def _records(status, frame, sdk, dataset):
    if status != sdk.RET_OK:
        raise FutuMarketError("upstream_failure", f"富途 {dataset} 读取失败，请检查 OpenD 行情权限和额度")
    if not hasattr(frame, "columns") or "code" not in frame.columns:
        raise FutuMarketError("invalid_response", f"富途 {dataset} 未返回柜台代码")
    return frame.to_dict(orient="records")


def _listing_date(value):
    try:
        day = date.fromisoformat(value)
        return None if day == date(1970, 1, 1) else day
    except (TypeError, ValueError):
        return None


def _nonnegative(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def _text(number):
    return None if number is None else format(number, "f")


def _item(symbol, quote, listing, day, asset_type, observed_at):
    value = quote.get("update_time")
    try:
        timestamp = datetime.fromisoformat(value)
        timestamp = timestamp.replace(tzinfo=HK_ZONE) if timestamp.tzinfo is None and " " in value else None
    except (TypeError, ValueError):
        timestamp = None
    if timestamp and (timestamp.date() > day or timestamp > observed_at):
        raise FutuMarketError("window_unavailable", "富途最新快照已超出指定收盘日期或观察时点")

    status = "unknown"
    if timestamp and timestamp.date() < day:
        status = "stale"
    elif timestamp and quote.get("suspension") is True:
        status = "suspended"
    elif timestamp and quote.get("suspension") is False:
        status = "normal"
    same_day = timestamp is not None and timestamp.date() == day
    close, previous, volume, amount = (
        _nonnegative(quote.get(field)) if same_day else None
        for field in ("last_price", "prev_close_price", "volume", "turnover")
    )
    # 首日的富途基准可能来自发行价或现价，不能当作交易所昨收。
    previous = previous if listing != day and previous else None
    traded = status == "normal" and bool(volume and amount)
    change = (close / previous - 1) * 100 if traded and close and previous else None
    denominator_field, valid_flag = ("outstanding_shares", "equity_valid") if asset_type == "STOCK" else (
        "trust_outstanding_units", "trust_valid")
    denominator = _nonnegative(quote.get(denominator_field)) if same_day and quote.get(valid_flag) is True else None
    rate = _nonnegative(quote.get("turnover_rate")) if traded and denominator else None
    return {
        "symbol": symbol, "listingDate": listing.isoformat() if listing else None,
        "providerTimestamp": timestamp.isoformat() if timestamp else None,
        "tradingStatus": status, "hasTrade": traded,
        "close": _text(close), "previousClose": _text(previous), "volume": _text(volume), "amount": _text(amount),
        "pctChange": _text(change), "turnoverRatePct": _text(rate), "turnoverDenominator": _text(denominator or None),
    }


def _require_state(context, sdk, allowed):
    status, state = context.get_global_state()
    if status != sdk.RET_OK or not isinstance(state, dict):
        raise FutuMarketError("upstream_failure", "富途港股市场状态暂不可用")
    market_state = state.get("market_hk")
    if market_state not in allowed:
        raise FutuMarketError("window_unavailable", "富途港股市场状态与所需交易时段不一致")
    return market_state


def _read_listings(context, sdk, symbols, day, asset_type):
    catalog = _records(*context.get_stock_basicinfo(sdk.Market.HK, stock_type=getattr(sdk.SecurityType, asset_type)),
                       sdk, "证券目录")
    if not catalog:
        raise FutuMarketError("insufficient_coverage", "富途未返回港股类别目录")
    reference = {"HK." + symbol[:-3]: symbol for symbol in symbols}
    listings, future = {}, set()
    for record in catalog:
        code = record["code"]
        if code not in reference or record.get("delisting") is not False:
            continue
        if record.get("stock_type") != asset_type or code in listings or code in future:
            raise FutuMarketError("invalid_response", "富途港股目录类型冲突或含重复柜台")
        listing = _listing_date(record.get("listing_date"))
        if listing and listing > day:
            future.add(code)
        else:
            listings[code] = listing
    return reference, listings, future


def _batches(listings):
    requested = sorted(listings)
    return [requested[offset:offset + SNAPSHOT_BATCH_SIZE] for offset in range(0, len(requested), SNAPSHOT_BATCH_SIZE)]


def _read_batch(context, sdk, batch, quotes, *, market_name="港股"):
    allowed = set(batch)
    for row in _records(*context.get_market_snapshot(batch), sdk, "批量快照"):
        code = row["code"]
        if code not in allowed or code in quotes:
            raise FutuMarketError("invalid_response", f"富途快照含请求外或重复{market_name}柜台")
        quotes[code] = row


def _pool_result(pool, quotes, day, asset_type, observed_at):
    reference, listings, future = pool
    return {
        "items": [_item(reference[code], row, listings[code], day, asset_type, observed_at)
                  for code, row in sorted(quotes.items())],
        "listedAfterTradeDate": sorted(reference[code] for code in future),
        "missingFromFutuCatalog": sorted(reference[code] for code in reference.keys() - listings.keys() - future),
        "missingFromSnapshot": sorted(reference[code] for code in listings.keys() - quotes.keys()),
    }


def read_futu_hk_close_snapshot(sdk, host, port, symbols, day, asset_type, *, clock=lambda: datetime.now(timezone.utc)):
    context = sdk.OpenQuoteContext(host=host, port=port)
    started_at = clock()
    try:
        _require_state(context, sdk, {"CLOSED"})
        pool = _read_listings(context, sdk, symbols, day, asset_type)
        batches = _batches(pool[1])
        quotes = {}
        for batch in batches:
            _read_batch(context, sdk, batch, quotes)
        _require_state(context, sdk, {"CLOSED"})
        observed_at = clock()
        result = _pool_result(pool, quotes, day, asset_type, observed_at)
        if not any(item["hasTrade"] for item in result["items"]):
            raise FutuMarketError("window_unavailable", "富途最新快照没有指定日期的有效成交")
        return {
            "source": {"providerId": "futu", "dataset": "get_market_snapshot", "marketState": "CLOSED",
                       "startedAt": started_at.isoformat(), "observedAt": observed_at.isoformat(),
                       "publishedAt": None, "batches": len(batches)},
            **result,
        }
    finally:
        context.close()


def read_futu_hk_intraday_snapshot(sdk, host, port, symbols, day, *, clock=lambda: datetime.now(timezone.utc)):
    context = sdk.OpenQuoteContext(host=host, port=port)
    try:
        state = _require_state(context, sdk, {"MORNING", "AFTERNOON"})
        pools = {kind: _read_listings(context, sdk, codes, day, kind) for kind, codes in symbols.items()}
        quotes = {kind: {} for kind in pools}
        batch_times = {kind: [] for kind in pools}
        started_at = clock()
        if started_at.astimezone(HK_ZONE).date() != day:
            raise FutuMarketError("window_unavailable", "富途盘中采集日期与请求不一致")
        for pair in zip_longest(_batches(pools["STOCK"][1]), _batches(pools["ETF"][1])):
            for kind, batch in zip(("STOCK", "ETF"), pair):
                if batch is not None:
                    _read_batch(context, sdk, batch, quotes[kind])
                    batch_times[kind].append(clock().isoformat())
        observed_at = clock()
        _require_state(context, sdk, {state})
        if any(not times for times in batch_times.values()):
            raise FutuMarketError("insufficient_coverage", "富途港股盘中截面缺少请求批次")
        return {
            "source": {
                "providerId": "futu", "marketState": state, "startedAt": started_at.isoformat(),
                "observedAt": observed_at.isoformat(), "batchTimes": batch_times,
            },
            "pools": {kind: _pool_result(pool, quotes[kind], day, kind, observed_at) for kind, pool in pools.items()},
        }
    finally:
        context.close()
