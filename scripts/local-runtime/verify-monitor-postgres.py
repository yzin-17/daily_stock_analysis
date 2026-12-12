"""从一致副本对账监测运行，并在隔离 PostgreSQL 验证调度、进程中断和租约边界。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from importlib import import_module
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.rule_monitor_postgres import PostgresRuleMonitorStore  # noqa: E402
from src.services.rule_monitor_history import RuleMonitorHistory  # noqa: E402
from src.services.rule_monitor_store import RuleMonitorStore, instant  # noqa: E402

migration = import_module("migrate-provider-postgres")
FIRST = datetime.fromisoformat("2026-12-02T09:35:00+08:00")
SECOND = FIRST + timedelta(days=1)
SOURCE = "official-rules/cn-stock-auction-fees"


class FrozenMonitor(RuleMonitorStore):
    def __init__(self, snapshot):
        self.path = snapshot.resolve(strict=True)

    def connection(self, write=False):
        assert not write
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return closing(db)


def compare_history(snapshot, pg):
    old = FrozenMonitor(snapshot)
    assert old.config() == pg.config()
    print("源调度", {k: pg.config()[k] for k in ("revision", "cron", "timezone", "nextRunAt")})
    for issues in (False, True):
        offset = 0
        while True:
            query = dict(offset=offset, limit=10, issues_only=issues)
            page = RuleMonitorHistory(old).read(**query)
            assert RuleMonitorHistory(pg).read(**query) == page
            for job in page["items"]:
                assert old.job(job["id"]) == pg.job(job["id"])
            offset += len(page["items"])
            if offset >= page["total"]:
                break
        print("仅问题" if issues else "全部运行", offset)


def race_to_schedule(store):
    gate = Barrier(2)

    def enqueue(identity):
        gate.wait(timeout=10)
        return store.schedule_due(identity)

    ids = [str(uuid4()), str(uuid4())]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(enqueue, ids))
    assert results.count(True) == 1
    assert store.job(ids[results.index(False)]) is None
    return ids[results.index(True)]


def prepare(snapshot, receipt):
    print("迁入并逐列核对", migration.migrate(snapshot, batch="monitor"))
    migration.migrate(snapshot, batch="monitor")
    migration.migrate(snapshot, batch="monitor", verify_only=True)
    now = [FIRST.timestamp() - 1]
    store = PostgresRuleMonitorStore(clock=lambda: now[0])
    compare_history(snapshot, store)
    baseline = RuleMonitorHistory(store).read()["total"]
    config = store.configure(store.config()["revision"], True, [SOURCE])
    schedule = store.set_schedule(config["revision"], "35 9 * * *", "Asia/Shanghai")
    assert schedule["nextRunAt"] == instant(FIRST.timestamp())
    assert not store.schedule_due(str(uuid4()))
    now[0] += 1
    first = race_to_schedule(store)
    assert store.job(first)["status"] == "queued" and store.job(first)["attempt"] == 0
    assert store.config()["nextRunAt"] == instant(SECOND.timestamp())
    receipt.write_text(json.dumps({"first": first, "baseline": baseline}))
    print("重启前已排队", first, instant(now[0]), flush=True)


def claim_and_stop(receipt):
    state = json.loads(receipt.read_text())
    store = PostgresRuleMonitorStore(clock=SECOND.timestamp)
    job = store.claim("interrupted-worker")
    assert job["id"] == state["second"] and job["attempt"] == 1
    print("领取已提交，进程中断", job["id"], job["startedAt"], flush=True)
    os._exit(23)


def recover(snapshot, receipt):
    state = json.loads(receipt.read_text())
    now = [FIRST.timestamp()]
    store = PostgresRuleMonitorStore(clock=lambda: now[0])
    job = store.claim("restarted-worker")
    assert job["id"] == state["first"] and job["status"] == "running" and job["attempt"] == 1
    assert store.claim("other-worker") is None
    assert store.finish(job["id"], "restarted-worker")
    assert not store.finish(job["id"], "restarted-worker")
    assert not store.schedule_due(str(uuid4()))
    assert store.config()["nextRunAt"] == instant(SECOND.timestamp())
    now[0] = SECOND.timestamp()
    second = race_to_schedule(store)
    receipt.write_text(json.dumps({**state, "second": second}))
    child = subprocess.run([sys.executable, "-B", __file__, "claim-and-stop", str(snapshot), str(receipt)])
    assert child.returncode == 23
    with store.connection() as db:
        lease = db.execute("SELECT lease FROM runs WHERE id=?", (second,)).fetchone()["lease"]
    assert lease == now[0] + 360
    now[0] = lease - 1
    assert store.claim("recovery-worker") is None and store.job(second)["status"] == "running"
    now[0] = lease
    assert not store.finish(second, "interrupted-worker")
    assert store.claim("recovery-worker") is None
    final = store.job(second)
    assert (final["status"], final["errorCode"], final["finishedAt"], final["attempt"]) == (
        "interrupted", "lease_expired", instant(lease), 1)
    assert not store.finish(second, "interrupted-worker") and store.claim("recovery-worker") is None
    assert not store.schedule_due(str(uuid4()))
    page = RuleMonitorHistory(store).read(limit=2)
    assert page["total"] == state["baseline"] + 2
    assert [(r["id"], r["status"], r["trigger"]) for r in page["items"]] == [
        (second, "interrupted", "scheduled"), (job["id"], "succeeded", "scheduled")]
    assert store.job(second) == final and store.config()["nextRunAt"] == instant((SECOND + timedelta(days=1)).timestamp())
    print("重启后原轮成功", job["id"], "中断原轮", second, final["errorCode"], final["finishedAt"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["prepare", "recover", "claim-and-stop"])
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    if (not __debug__ or os.getenv("DSA_ISOLATED_MAIN_DB") != "ledger_fixture"
            or os.getenv("DSA_POSTGRES_DB") != "dsa_fixture" or os.getenv("DSA_POSTGRES_HOST") != "127.0.0.1"):
        parser.error("请通过 infra 隔离专库入口以正常 Python 模式运行")
    if args.phase == "claim-and-stop":
        claim_and_stop(args.receipt)
    elif args.phase == "prepare":
        prepare(args.snapshot, args.receipt)
    else:
        recover(args.snapshot, args.receipt)
