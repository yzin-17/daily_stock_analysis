"""以同一 BaoStock 会话读取沪深因子样本的交易日历与日线。"""

from datetime import date, datetime, time, timedelta, timezone
import math
from zoneinfo import ZoneInfo

from .baostock_research_prices import _records


def _optional_number(value, *, positive=False):
    if value in ("", None):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("BaoStock 因子日线数值无效")
    return number if number > 0 or not positive else None


def _calendar(sdk, start, end):
    result = sdk.query_trade_dates(start_date=start, end_date=end)
    if result.error_code != "0":
        raise RuntimeError("BaoStock 交易日历暂不可读")
    dates = []
    while result.error_code == "0" and result.next():
        row = dict(zip(result.fields, result.get_row_data(), strict=True))
        session = date.fromisoformat(row["calendar_date"]).isoformat()
        if (not start <= session <= end or (dates and session <= dates[-1][0])
                or row["is_trading_day"] not in {"0", "1"} or len(dates) >= 367):
            raise ValueError("BaoStock 因子样本日历无效")
        dates.append((session, row["is_trading_day"]))
    if result.error_code != "0":
        raise RuntimeError("BaoStock 交易日历返回不完整")
    expected = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if len(dates) != expected:
        raise ValueError("BaoStock 交易日历日期不完整")
    return [day for day, trading in dates if trading == "1"]


def read_factor_series(adapter, symbols, start, end):
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    limit = now.date() if now.time() >= time(15) else now.date() - timedelta(days=1)
    effective_end = min(end, limit.isoformat())
    instruments = []
    if start > effective_end:
        calendar = []
        instruments = [{"symbol": symbol, "status": "unavailable", "bars": []} for symbol in symbols]
    else:
        with adapter._baostock_session() as sdk:
            calendar = _calendar(sdk, start, effective_end)
            known_days = set(calendar)
            for symbol in symbols:
                code = adapter._convert_stock_code(symbol)
                try:
                    basic = _records(sdk.query_stock_basic(code=code), code, 2)
                    if len(basic) != 1 or basic[0].get("type") != "1":
                        raise RuntimeError("标的未被 BaoStock 确认为股票")
                    rows = _records(sdk.query_history_k_data_plus(
                        code, "date,code,close,volume,tradestatus,adjustflag",
                        start_date=start, end_date=effective_end, frequency="d", adjustflag="2",
                    ), code, 367)
                except RuntimeError:
                    instruments.append({"symbol": symbol, "status": "unavailable", "bars": []})
                    continue
                bars = []
                for row in rows:
                    day = row["date"]
                    if (day not in known_days or (bars and day <= bars[-1]["date"])
                            or row["tradestatus"] not in {"0", "1"} or row["adjustflag"] != "2"):
                        raise ValueError("BaoStock 因子日线日期、状态或复权口径无效")
                    bars.append({"date": day, "status": "normal" if row["tradestatus"] == "1" else "suspended",
                                 "close": _optional_number(row["close"], positive=True),
                                 "volume": _optional_number(row["volume"])})
                instruments.append({"symbol": symbol, "status": "observed" if bars else "unavailable", "bars": bars})
    return {"providerId": "baostock", "adjustment": "qfq", "start": start, "end": end,
            "observedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "calendar": calendar, "instruments": instruments}
