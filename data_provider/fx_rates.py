"""既有 Yahoo 汇率查询适配；不读取组合业务或配置。"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Any


@dataclass(frozen=True)
class FxClose:
    rate_date: date
    value: float


def fetch_fx_rate_from_yfinance(
    *, from_currency: str, to_currency: str, as_of_date: date, sdk: Any = None,
) -> FxClose | None:
    """返回日期上界内最后一根有效未复权日线的日期与收盘值。"""
    if sdk is None:
        try:
            import yfinance as sdk
        except Exception:
            return None
    history = sdk.Ticker(f"{from_currency}{to_currency}=X").history(
        start=(as_of_date - timedelta(days=7)).isoformat(),
        end=(as_of_date + timedelta(days=1)).isoformat(),
        interval="1d", auto_adjust=False,
    )
    if history is None or history.empty or "Close" not in history:
        return None
    for stamp, close in history["Close"].dropna().sort_index(ascending=False).items():
        rate_date = stamp.date() if isinstance(stamp, datetime) else stamp
        if type(rate_date) is not date or rate_date > as_of_date:
            continue
        value = float(close)
        if isfinite(value) and value > 0:
            return FxClose(rate_date=rate_date, value=value)
    return None
