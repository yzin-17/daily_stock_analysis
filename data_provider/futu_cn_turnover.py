"""沪深股票盘中换手截面。"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .futu_hk_close_snapshot import _batches, _nonnegative, _records, _text
from .futu_market import FutuMarketError
from .futu_snapshot_budget import reserve_snapshot

CN_ZONE = ZoneInfo("Asia/Shanghai")
CN_STOCK_PLATE = "SH.LIST3000005"


def _open_state(context, sdk):
    status, data = context.get_global_state()
    if status != sdk.RET_OK or not isinstance(data, dict):
        raise FutuMarketError("upstream_failure", "富途沪深市场状态暂不可用")
    state = data.get("market_sh")
    if state not in {"MORNING", "AFTERNOON"} or data.get("market_sz") != state:
        raise FutuMarketError("window_unavailable", "富途沪深市场未处于同一连续竞价时段")
    return state


def _turnover_row(row, day, observed_at):
    code = row["code"]
    market, ticker = code.split(".", 1)
    if market not in {"SH", "SZ"} or row.get("equity_valid") is not True or row.get("suspension") is not False:
        return None
    try:
        timestamp = datetime.strptime(row["update_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_ZONE)
    except (KeyError, TypeError, ValueError):
        return None
    if timestamp.date() != day or timestamp > observed_at:
        return None
    volume, amount, shares = (_nonnegative(row.get(field)) for field in ("volume", "turnover", "outstanding_shares"))
    rate = _nonnegative(row.get("turnover_rate"))
    if not (volume and amount and shares) or rate is None:
        return None
    return {"symbol": f"{ticker}.{market}", "providerTimestamp": timestamp.isoformat(), "turnoverRatePct": _text(rate)}


def read_futu_cn_turnover(sdk, host, port, day, *, clock=lambda: datetime.now(timezone.utc)):
    context = sdk.OpenQuoteContext(host=host, port=port)
    try:
        state = _open_state(context, sdk)
        catalog = _records(*context.get_plate_stock(CN_STOCK_PLATE), sdk, "沪深股票板块")
        symbols = {row["code"] for row in catalog}
        if not symbols or len(symbols) != len(catalog):
            raise FutuMarketError("insufficient_coverage", "富途沪深股票目录缺失或重复")
        batches = _batches(symbols)
        if not reserve_snapshot(host, port, len(batches)):
            raise FutuMarketError("rate_limited", "富途 OpenD 快照额度不足以读取沪深股票截面")
        started_at = clock()
        if started_at.astimezone(CN_ZONE).date() != day:
            raise FutuMarketError("window_unavailable", "富途取数日期与请求交易日不一致")
        quotes = []
        for batch in batches:
            rows = _records(*context.get_market_snapshot(batch), sdk, "沪深换手批量快照")
            returned = {row["code"] for row in rows}
            if len(returned) != len(rows) or not returned <= set(batch):
                raise FutuMarketError("invalid_response", "富途沪深快照含重复或请求外标的")
            quotes.extend(rows)
        observed_at = clock()
        if _open_state(context, sdk) != state:
            raise FutuMarketError("window_unavailable", "富途沪深连续竞价时段已经切换")
        items = [item for row in quotes if (item := _turnover_row(row, day, observed_at)) is not None]
        return {
            "tradeDate": day.isoformat(),
            "source": {"providerId": "futu", "startedAt": started_at.isoformat(), "observedAt": observed_at.isoformat(),
                       "catalogCount": len(symbols), "sourceRows": len(quotes)},
            "items": items,
        }
    finally:
        context.close()
