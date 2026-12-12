"""Read the original bars and both corporate-action views in one BaoStock session."""

from datetime import date, datetime, timezone


_DAILY_FIELDS = "date,code,close,preclose,volume,amount,tradestatus,adjustflag"


def _records(result, code, limit):
    rows = []
    while result.error_code == "0" and result.next():
        values = result.get_row_data()
        row = dict(zip(result.fields, values, strict=True))
        if row.get("code") != code or len(rows) >= limit:
            raise ValueError("BaoStock research response identity or row count is invalid")
        rows.append(row)
    if result.error_code != "0":
        raise RuntimeError("BaoStock research response was incomplete")
    return rows


def read_research_prices(adapter, symbol, start, end):
    code = adapter._convert_stock_code(symbol)
    years = list(range(date.fromisoformat(start).year, date.fromisoformat(end).year + 1))
    with adapter._baostock_session() as sdk:
        bars = _records(sdk.query_history_k_data_plus(
            code, _DAILY_FIELDS, start_date=start, end_date=end, frequency="d", adjustflag="3",
        ), code, 63)
        # Date coverage is checked again against the caller's trading calendar.
        if not bars or bars[0].get("date") != start or bars[-1].get("date") != end:
            return {"status": "window_unavailable"}
        factors = _records(sdk.query_adjust_factor(
            code=code, start_date=start, end_date=end,
        ), code, 63)
        actions = [{
            "year": year,
            "records": _records(sdk.query_dividend_data(
                code=code, year=str(year), yearType="operate",
            ), code, 64),
        } for year in years]
    return {
        "status": "observed",
        "source": "baostock",
        "symbol": symbol,
        "start": start,
        "end": end,
        "observedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "bars": bars,
        "factors": factors,
        "actions": actions,
    }
