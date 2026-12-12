"""核对旧库逐表处置，并把迁移登记、旧预算及意外历史行保存在私有 SQLite 归档中。"""

import argparse
from contextlib import closing
from importlib import import_module
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from hashlib import sha256

BATCHES = import_module("migrate-provider-postgres").BATCHES
retention = import_module("dsa-state-retention")
ARCHIVE = {"schema_migrations", "thesis_ledger_provider_request_budget"}
RETIRED = {
    "agent_provider_turns", "conversation_messages", "conversation_session_states", "conversation_summaries",
    "analysis_history", "llm_usage", "alert_rules", "alert_triggers", "alert_notifications", "alert_cooldowns",
    "decision_signals", "decision_signal_feedback", "decision_signal_outcomes", "screening_runs", "backtest_results",
    "backtest_summaries", "skill_opinion_samples", "skill_opinion_outcomes", "intelligence_sources",
    "intelligence_items", "news_intel", "fundamental_snapshot", "stock_daily", "portfolio_accounts",
    "portfolio_cash_ledger", "portfolio_corporate_actions", "portfolio_daily_snapshots",
    "portfolio_position_lots", "portfolio_positions", "portfolio_trades",
}


def verify_archive(path, expected):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or retention.database_inventory(db) != expected:
            raise ValueError("留存副本与原快照逐表不符")


def preserve(source, destination, expected):
    destination = destination.resolve()
    if destination.exists():
        verify_archive(destination, expected)
        return
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=destination.parent, prefix=".p2d-")
    os.close(fd)
    pending = Path(filename)
    try:
        with closing(sqlite3.connect(pending)) as db, db:
            for table, info in expected.items():
                name = retention.quoted(table)
                ddl, = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                db.execute(ddl)
                marks = ",".join("?" for _ in info["columns"])
                db.executemany(f"INSERT INTO {name} VALUES ({marks})", source.execute(f"SELECT * FROM {name}"))
                for statement, in source.execute("SELECT sql FROM sqlite_master WHERE type='index' "
                                                 "AND tbl_name=? AND sql IS NOT NULL", (table,)):
                    db.execute(statement)
        verify_archive(pending, expected)
        try:
            os.link(pending, destination)
        except FileExistsError:
            verify_archive(destination, expected)
    finally:
        pending.unlink(missing_ok=True)


def audit(snapshot, destination):
    batches = {table: batch for batch, names in BATCHES.items() for table in names}
    with closing(sqlite3.connect(snapshot.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("源快照完整性检查失败")
        inventory = retention.database_inventory(db)
        records, kept = {}, {}
        for table, entry in inventory.items():
            count = len(entry["rows"])
            if table in batches:
                action = "迁入"
            elif table in ARCHIVE:
                action = "备份留存"
            elif table in RETIRED:
                action = "历史留存" if count else "空表跳过"
            else:
                action = "未分类表留存"
            if action in {"备份留存", "历史留存", "未分类表留存"}:
                kept[table] = entry
            pk = sorted((col["pk"], col["name"]) for col in entry["columns"] if col["pk"])
            records[table] = {"处置": action, "批次": batches.get(table), "行数": count,
                              "主键": [name for _, name in pk],
                              "行摘要": sha256(json.dumps(entry["rows"]).encode()).hexdigest()}
        preserve(db, destination, kept)
    return {"表": records, "源端未建表": sorted((ARCHIVE | RETIRED | batches.keys()) - inventory.keys())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.snapshot, args.archive), ensure_ascii=False, indent=2))
