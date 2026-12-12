"""在一个事务内导入 SQLite 快照中的指定批次控制表，并逐字段复核。"""

import argparse
from contextlib import closing, nullcontext
from datetime import date
from pathlib import Path
import sqlite3
import sys

from psycopg import sql
from psycopg.rows import tuple_row

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.minute_postgres import connect  # noqa: E402
from src.data.rule_monitor_postgres import PostgresRuleMonitorStore  # noqa: E402


BATCHES = {
    "provider": tuple("thesis_ledger_" + name for name in
                      ("provider_config", "provider_tombstone", "provider_oauth_session", "account_access",
                       "capability_verification")),
    "policy": tuple("thesis_ledger_" + name for name in
                    ("policy_state", "policy_history", "route_admission_v3", "provider_health")),
    "catalog": tuple("thesis_ledger_catalog_" + name for name in ("generation", "job", "ack")),
    "fx": ("portfolio_fx_rates",),
}


MONITOR_BATCHES = {
    "monitor": ("config", "schedule", "runs", "run_metadata", "run_failures"),
    "materials": ("versions", "latest", "version_snapshots", "rule_material_coverage_v1"),
}


def normalize_fx_rows(rows, columns):
    day = columns.index("rate_date")
    stale = columns.index("is_stale")
    normalized = []
    for record in rows:
        row = list(record)
        row[day] = date.fromisoformat(row[day])
        if row[stale] not in (0, 1):
            raise ValueError("源汇率存在无效的时效标志")
        row[stale] = bool(row[stale])
        normalized.append(tuple(row))
    return normalized


def advance_fx_identity(cur):
    # 显式导入旧 ID 不会推进 identity。只前移，且与本批导入一起提交或回滚。
    max_id, = cur.execute("SELECT max(id) FROM portfolio_fx_rates").fetchone()
    last_id, called = cur.execute("SELECT last_value, is_called FROM portfolio_fx_rates_id_seq").fetchone()
    if max_id is not None and last_id + int(called) <= max_id:
        cur.execute(sql.SQL("ALTER TABLE portfolio_fx_rates ALTER COLUMN id RESTART WITH {}").format(
            sql.Literal(max_id + 1)))


def migrate(snapshot, *, verify_only=False, batch="provider", target_db=None):
    tables = (BATCHES | MONITOR_BATCHES)[batch]
    uri = snapshot.resolve(strict=True).as_uri() + "?mode=ro"
    counts = {}
    with closing(sqlite3.connect(uri, uri=True)) as source, (connect() if target_db is None else nullcontext(target_db)) as target:
        source.execute("BEGIN")
        with target.cursor(row_factory=tuple_row) as cur:
            for table in tables:
                ident = sql.Identifier("rule_monitor", table) if batch in MONITOR_BATCHES else sql.Identifier(table)
                cur.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(ident))
                cur.execute(sql.SQL("SELECT * FROM {} LIMIT 0").format(ident))
                columns = [col.name for col in cur.description]
                fields = ",".join(columns)
                info = source.execute(f'PRAGMA table_info("{table}")').fetchall()
                if not info and table in {"thesis_ledger_provider_oauth_session", "thesis_ledger_account_access",
                                          "thesis_ledger_capability_verification", "rule_material_coverage_v1"}:
                    rows = []
                else:
                    if {v[1] for v in info} != set(columns):
                        raise ValueError(f"{table} 源端列与目标列不一致")
                    rows = source.execute(f'SELECT {fields} FROM "{table}"').fetchall()
                if table == "portfolio_fx_rates":
                    rows = normalize_fx_rows(rows, columns)
                if table == "version_snapshots":
                    pos = columns.index("body")
                    rows = [(*row[:pos], PostgresRuleMonitorStore.encode_snapshot_body(row[pos]), *row[pos + 1:])
                            for row in rows]
                if rows and not verify_only:
                    statement = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
                        ident, sql.SQL(",").join(map(sql.Identifier, columns)),
                        sql.SQL(",").join([sql.Placeholder()] * len(columns)))
                    cur.executemany(statement, rows)
                loaded = cur.execute(sql.SQL("SELECT * FROM {}").format(ident)).fetchall()
                if len(loaded) != len(rows) or set(loaded) != set(rows):
                    raise ValueError(f"{table} 的主键、内容或行数不符，本批回滚")
                if table == "portfolio_fx_rates" and not verify_only:
                    advance_fx_identity(cur)
                counts[table.removeprefix("thesis_ledger_")] = len(rows)
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--batch", choices=(*BATCHES, *MONITOR_BATCHES), default="provider")
    args = parser.parse_args()
    try:
        print(migrate(args.snapshot, verify_only=args.verify_only, batch=args.batch))
    except Exception as error:
        # 数据库约束错误的 DETAIL 可能含有原行，命令行只报告类型。
        sys.exit(f"来源控制表迁移未通过（{type(error).__name__}）")
