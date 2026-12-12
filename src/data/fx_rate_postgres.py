"""DSA 专库汇率仓储，按币对与时点读取，冲突更新保留原 ID。"""

from datetime import date, datetime

from src.data.fx_rate_repository import FxRate
from src.data.minute_postgres import connect


class PostgresFxRateRepository:
    def get_latest_fx_rate(self, *, from_currency: str, to_currency: str, as_of: date) -> FxRate | None:
        with connect() as db:
            row = db.execute(
                "SELECT * FROM portfolio_fx_rates WHERE from_currency=%s AND to_currency=%s "
                "AND rate_date<=%s ORDER BY rate_date DESC LIMIT 1",
                (from_currency, to_currency, as_of),
            ).fetchone()
        return FxRate.from_row(row) if row is not None else None

    def save_fx_rate(
        self, *, from_currency: str, to_currency: str, rate_date: date, rate: float,
        source: str = "manual", is_stale: bool = False, fetched_at: datetime | None = None,
    ) -> None:
        with connect() as db:
            db.execute(
                "INSERT INTO portfolio_fx_rates (from_currency,to_currency,rate_date,rate,source,is_stale,updated_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (from_currency,to_currency,rate_date) DO UPDATE "
                "SET rate=excluded.rate,source=excluded.source,is_stale=excluded.is_stale,updated_at=excluded.updated_at",
                (from_currency, to_currency, rate_date, rate, source, is_stale,
                 (fetched_at or datetime.now()).isoformat(sep=" ", timespec="microseconds")),
            )

    def close(self):
        """连接已随每次查询或写入关闭。"""
