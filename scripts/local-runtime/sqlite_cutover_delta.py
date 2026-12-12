"""停写后按原 SQLite 主键保全差异，从冻结副本恢复并核对每张表。"""

import argparse
import base64
from contextlib import closing
from datetime import date
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

from psycopg import sql
from psycopg.rows import tuple_row

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.minute_postgres import connect  # noqa: E402

migration = import_module("migrate-provider-postgres")
retention = import_module("dsa-state-retention")
STOCK, MONITOR = "stock_analysis.db", "rule-source-monitor.sqlite"
GROUPS = {STOCK: migration.BATCHES, MONITOR: migration.MONITOR_BATCHES}


def digest_rows(rows):
    return sha256(json.dumps(sorted(retention.row_digest(row) for row in rows)).encode()).hexdigest()


def frozen(path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1", uri=True))


def source_files(base):
    hashes = json.loads((base / "snapshot.json").read_text())["sha256"]
    for name in GROUPS:
        if hashes[name] != sha256((base / name).read_bytes()).hexdigest():
            raise ValueError(f"{name} 冻结快照摘要不符")
    return hashes


def sqlite_row(table, columns, record):
    row = list(record)
    if table == "portfolio_fx_rates":
        day, stale = columns.index("rate_date"), columns.index("is_stale")
        if not isinstance(row[day], date) or not isinstance(row[stale], bool):
            raise ValueError("不符合迁移时的汇率日期或时效类型")
        row[day], row[stale] = row[day].isoformat(), int(row[stale])
    if table == "version_snapshots":
        body = columns.index("body")
        if row[body] is not None:
            row[body] = row[body].decode("utf-8")
    return tuple(row)


def preserve(base, destination):
    summary = {"baseline": source_files(base), "tables": {}}
    with connect() as pg, pg.cursor(row_factory=tuple_row) as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        for name, batches in GROUPS.items():
            tables = {table for group in batches.values() for table in group}
            with frozen(base / name) as db:
                names = {n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                for table in sorted(names | tables):
                    quoted = retention.quoted(table)
                    info = db.execute(f"PRAGMA table_info({quoted})").fetchall()
                    rows = db.execute(f"SELECT * FROM {quoted}").fetchall() if info else []
                    before = digest_rows(rows)
                    result = {"source": name, "before": before, "beforeRows": len(rows), "after": before,
                              "afterRows": len(rows), "deletes": [], "writes": []}
                    summary["tables"][table] = result
                    if table not in tables:
                        continue
                    ident = sql.Identifier("rule_monitor", table) if name == MONITOR else sql.Identifier(table)
                    if not info:
                        if cur.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(ident)).fetchone():
                            raise ValueError(f"{table} 在旧库缺少结构且目标已有记录，需补齐回退映射")
                        continue
                    columns = [r[1] for r in info]
                    keys = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
                    if not keys:
                        raise ValueError(f"{table} 缺少可恢复的主键")
                    result.update(columns=columns, keys=keys)
                    indices = [columns.index(key) for key in keys]

                    def by_key(row):
                        return tuple(row[i] for i in indices)

                    old = {by_key(row): row for row in rows}
                    query = sql.SQL("SELECT {} FROM {}").format(sql.SQL(",").join(map(sql.Identifier, columns)), ident)
                    current = [sqlite_row(table, columns, row) for row in cur.execute(query)]
                    new = {by_key(row): row for row in current}
                    result.update(after=digest_rows(current), afterRows=len(new))
                    result["deletes"] = [list(map(retention.encoded, key)) for key in sorted(old.keys() - new.keys())]
                    result["writes"] = [list(map(retention.encoded, row)) for key, row in sorted(new.items()) if old.get(key) != row]
    # 先完整落盘，再公布增量包，已有同名包须与本次停写点内容一致。
    with tempfile.NamedTemporaryFile(mode="w+", dir=destination.parent) as out:
        json.dump(summary, out, ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
        try:
            os.link(out.name, destination)
        except FileExistsError:
            if json.loads(destination.read_text()) != summary:
                raise ValueError("已有增量包与停写点不符")
    return summary


def decoded(values):
    return tuple(base64.b64decode(value, validate=True) if typ == "bytes" else value for typ, value in values)


def restore(base, journal, destination, expected_sha256):
    raw = journal.read_bytes()
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("增量包摘要与停写回执不符")
    changes = json.loads(raw)
    if changes["baseline"] != source_files(base) or destination.exists():
        raise ValueError("回退需要同一冻结基线和新的输出目录")
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        pending = Path(staging) / "restored"
        pending.mkdir(mode=0o700)
        for name in GROUPS:
            path = pending / name
            shutil.copyfile(base / name, path)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("PRAGMA journal_mode=DELETE")
                db.execute("BEGIN IMMEDIATE")
                entries = {t: s for t, s in changes["tables"].items() if s["source"] == name}
                tables = {t for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                if not tables <= entries.keys():
                    raise ValueError("逐表清单不完整")
                for table, entry in entries.items():
                    if table not in tables:
                        if entry["afterRows"] or entry["writes"] or entry["deletes"]:
                            raise ValueError(f"{table} 缺少回退结构")
                        continue
                    quoted = retention.quoted(table)
                    if entry["deletes"]:
                        where = " AND ".join(retention.quoted(k) + "=?" for k in entry["keys"])
                        db.executemany(f"DELETE FROM {quoted} WHERE {where}", map(decoded, entry["deletes"]))
                    if entry["writes"]:
                        cols = list(map(retention.quoted, entry["columns"]))
                        keys = list(map(retention.quoted, entry["keys"]))
                        updates = ",".join(f"{c}=excluded.{c}" for c in cols if c not in keys)
                        action = "UPDATE SET " + updates if updates else "NOTHING"
                        query = (f"INSERT INTO {quoted} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
                                 f"ON CONFLICT ({','.join(keys)}) DO {action}")
                        db.executemany(query, map(decoded, entry["writes"]))
                    rows = db.execute(f"SELECT * FROM {quoted}").fetchall()
                    if len(rows) != entry["afterRows"] or digest_rows(rows) != entry["after"]:
                        raise ValueError(f"{table} 回退结果与停写点不符")
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("回退库完整性检查失败")
        pending.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="在新目录中离线重建并核验回退库")
    parser.add_argument("base", type=Path)
    parser.add_argument("journal", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    restore(args.base, args.journal, args.destination, args.sha256)
