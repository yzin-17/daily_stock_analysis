"""隔离专库核验汇率旧 ID、历史双向报价、可重复迁移以及新增 ID。"""

import argparse
from contextlib import closing
from datetime import date, timedelta
from importlib import import_module
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.fx_rate_postgres import PostgresFxRateRepository  # noqa: E402
from src.data.fx_rate_repository import FxRate, FxRateRepository  # noqa: E402
from src.data.minute_postgres import connect  # noqa: E402
from src.services.fx_rate_service import build_fx_rates, cached_fx_rate  # noqa: E402

migration = import_module("migrate-provider-postgres")
inventory = import_module("audit-stock-sqlite")


class FrozenFxRates(FxRateRepository):
    def __init__(self, snapshot):
        super().__init__(str(snapshot))
        self._connection = sqlite3.connect(snapshot.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
        self._connection.row_factory = sqlite3.Row


def check_history(snapshot, pg):
    with closing(FrozenFxRates(snapshot)) as old, connect() as db:
        rows = old._connect().execute("SELECT * FROM portfolio_fx_rates ORDER BY id").fetchall()
        for row in rows:
            original = FxRate.from_row(row)
            actual = db.execute("SELECT * FROM portfolio_fx_rates WHERE id=%s", (original.id,)).fetchone()
            assert actual and FxRate.from_row(actual) == original
            for offset in (-1, 0):
                day = original.rate_date + timedelta(days=offset)
                for source, target in ((original.from_currency, original.to_currency),
                                       (original.to_currency, original.from_currency)):
                    query = dict(from_currency=source, to_currency=target, as_of=day)
                    assert old.get_latest_fx_rate(**query) == pg.get_latest_fx_rate(**query)
                    assert cached_fx_rate(repo=old, **query) == cached_fx_rate(repo=pg, **query)
        assert rows, "此验收使用至少有一条历史报价的快照"
        return FxRate.from_row(max(rows, key=lambda r: r["rate_date"])), max(r["id"] for r in rows)


def api_row(repo, source, target, day):
    def unexpected_fetch(**kwargs):
        raise AssertionError("历史汇率缓存意外要求访问上游")
    return build_fx_rates(target, [source], day, repo=repo, fetch=unexpected_fetch)["rates"][0]


def exercise(phase, snapshot, receipt):
    pg = PostgresFxRateRepository()
    if phase == "prepare":
        for batch in migration.BATCHES:
            print(batch, migration.migrate(snapshot, batch=batch), flush=True)
            migration.migrate(snapshot, batch=batch, verify_only=True)
        migration.migrate(snapshot, batch="fx")
    with connect() as db:
        tables = {r["tablename"] for r in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
        assert tables.isdisjoint(inventory.RETIRED | inventory.ARCHIVE)
        assert all(t in tables for group in migration.BATCHES.values() for t in group)
    last, max_id = check_history(snapshot, pg)
    source, target, day = last.from_currency, last.to_currency, last.rate_date
    with closing(FrozenFxRates(snapshot)) as old:
        for a, b in ((source, target), (target, source)):
            result = api_row(pg, a, b, day)
            assert result == api_row(old, a, b, day)
            print("历史汇率", last.id, a, b, day, result["rate"], result["provider"])
        next_day = day + timedelta(days=1)
        query = dict(from_currency=source, to_currency=target, as_of=next_day)
        if phase == "prepare":
            assert pg.get_latest_fx_rate(**query) == old.get_latest_fx_rate(**query) == last
            new = dict(from_currency=source, to_currency=target, rate_date=next_day, source="p2d-controlled")
            pg.save_fx_rate(**new, rate=7.25)
            saved = pg.get_latest_fx_rate(**query)
            assert saved and saved.id > max_id and saved.rate == 7.25 and saved.rate_date == next_day
            pg.save_fx_rate(**new, rate=7.5, is_stale=True)
            receipt.write_text(json.dumps({"id": saved.id}))
    saved = pg.get_latest_fx_rate(**query)
    assert saved.id == json.loads(receipt.read_text())["id"] and saved.id > max_id
    assert (saved.from_currency, saved.to_currency, saved.rate_date, saved.rate, saved.source, saved.is_stale) == (
        source, target, next_day, 7.5, "p2d-controlled", True)
    assert api_row(pg, target, source, next_day)["rate"] == 1 / 7.5
    assert pg.get_latest_fx_rate(**{**query, "as_of": day}) == last
    print("受控新增并更新", saved.id, saved.rate_date, saved.rate, saved.source, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "verify"))
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    with connect() as db:
        if not (os.environ.get("DSA_ISOLATED_MAIN_DB") and db.info.dbname == "dsa_fixture" and db.info.user == "dsa_fixture_app"):
            sys.exit("此验收只允许隔离专库")
    exercise(args.phase, args.snapshot, args.receipt)
