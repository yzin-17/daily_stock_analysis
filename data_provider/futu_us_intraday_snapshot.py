"""用同一富途连接交错读取美股常规盘股票和 ETF。"""

from datetime import datetime, timezone
from itertools import zip_longest

from .futu_hk_close_snapshot import _batches, _read_batch
from .futu_market import FutuMarketError
from .futu_quote_rights import quote_right_state, read_quote_rights
from .futu_us_close_snapshot import _market_state, _match_listings, _pool_result, _read_catalogs

ASSET_TYPES = ("STOCK", "ETF")


def read_futu_us_intraday_snapshot(sdk, host, port, references, market_open, market_close, *,
                                   clock=lambda: datetime.now(timezone.utc)):
    context = sdk.OpenQuoteContext(host=host, port=port)
    try:
        _market_state(context, sdk, intraday=True)
        rights = read_quote_rights(context, sdk)
        admission = quote_right_state(rights, "US")
        if admission != "allowed":
            code = "permission_denied" if admission == "permission_missing" else "permission_unverified"
            raise FutuMarketError(code, "富途未确认美股常规盘的实时行情权限")
        catalogs = _read_catalogs(context, sdk)
        pools = {kind: _match_listings(catalogs, references[kind], kind, market_open.date()) for kind in ASSET_TYPES}
        batches = {kind: _batches(pool[0]) for kind, pool in pools.items()}
        if not all(batches.values()):
            raise FutuMarketError("insufficient_coverage", "富途美股盘中截面缺少一个证券池")

        quotes = {kind: {} for kind in ASSET_TYPES}
        timings = {kind: [] for kind in ASSET_TYPES}
        by_code = {kind: {} for kind in ASSET_TYPES}
        for pair in zip_longest(*(batches[kind] for kind in ASSET_TYPES)):
            for kind, batch in zip(ASSET_TYPES, pair):
                if batch is None:
                    continue
                started = clock()
                if not market_open <= started < market_close:
                    raise FutuMarketError("window_unavailable", "富途美股盘中取数已超出常规交易时段")
                before = len(quotes[kind])
                _read_batch(context, sdk, batch, quotes[kind], market_name="美股")
                observed = clock()
                timings[kind].append({"startedAt": started.isoformat(), "observedAt": observed.isoformat(),
                                      "requested": len(batch), "returned": len(quotes[kind]) - before})
                by_code[kind].update(dict.fromkeys(batch, observed))
        state = _market_state(context, sdk, intraday=True)
        observed_at = clock()
        if observed_at >= market_close:
            raise FutuMarketError("window_unavailable", "富途美股盘中取数已超出常规交易时段")
        if not all(quotes.values()):
            raise FutuMarketError("insufficient_coverage", "富途美股未返回完整的股票与 ETF 双池")
        return {
            "source": {"providerId": "futu", "dataset": "get_market_snapshot", "marketState": state,
                       "quoteRight": rights["US"], "startedAt": timings["STOCK"][0]["startedAt"],
                       "observedAt": observed_at.isoformat(), "batchTimes": timings},
            "pools": {kind: _pool_result(pools[kind], quotes[kind], kind, market_open, market_close, observed_at,
                                         batch_observations=by_code[kind]) for kind in ASSET_TYPES},
        }
    finally:
        context.close()
