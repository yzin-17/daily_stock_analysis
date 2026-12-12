"""在隔离专库对账目录代次、增量、确认和刷新任务，跨进程重放租约边界。"""

import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from frozen_control import FrozenControl  # noqa: E402
from src.data.minute_postgres import connect  # noqa: E402
from src.data.provider_postgres import PostgresCatalogStore  # noqa: E402
from src.services import thesis_ledger_control as control  # noqa: E402
from src.services.thesis_ledger_catalog_contract import current_catalog_row  # noqa: E402
from src.services.thesis_ledger_catalog_worker import stop_catalog_worker  # noqa: E402


PAGE_SIZE = 500


def compare_pages(left, right):
    assert len(left) == len(right)
    pages = 0
    for offset in range(0, len(left), PAGE_SIZE):
        assert left[offset:offset + PAGE_SIZE] == right[offset:offset + PAGE_SIZE]
        pages += 1
    return pages


def identity(item):
    return item["canonicalCode"], item["market"], item["instrumentType"]


def check_catalog(source, target):
    with source._connect() as db:
        retained = db.execute("SELECT * FROM thesis_ledger_catalog_generation ORDER BY generation").fetchall()
        confirmations = db.execute("SELECT * FROM thesis_ledger_catalog_ack").fetchall()
    latest = retained[-1]["cursor"]
    results = []
    for raw in retained:
        cursor = raw["cursor"]
        # snapshot 只接受最新游标；留存代次按原键读取，delta 从每个原游标访问。
        with target._connect() as db:
            migrated = db.execute("SELECT * FROM thesis_ledger_catalog_generation WHERE cursor=?", (cursor,)).fetchone()
        before, after = current_catalog_row(raw), current_catalog_row(migrated)
        entries = before.pop("items")
        pages = compare_pages(entries, after.pop("items"))
        assert before == after
        lhs, rhs = source.catalog_delta(cursor), target.catalog_delta(cursor)
        changed, deleted = rhs.pop("items"), rhs.pop("deleted")
        change_pages = compare_pages(lhs.pop("items"), changed)
        deletion_pages = compare_pages(lhs.pop("deleted"), deleted)
        assert lhs == rhs and rhs["cursor"] == latest and rhs["fromCursor"] == cursor
        reconstructed = {identity(item): item for item in entries}
        for item in deleted:
            del reconstructed[identity(item)]
        reconstructed.update((identity(item), item) for item in changed)
        current = source.catalog_snapshot(latest)
        compare_pages([reconstructed[k] for k in sorted(reconstructed)], current["items"])
        results.append([cursor, len(entries), pages, len(changed), change_pages, len(deleted), deletion_pages])
    current, expected = target.catalog_snapshot(latest), source.catalog_snapshot(latest)
    compare_pages(current.pop("items"), expected.pop("items"))
    assert current == expected
    for row in confirmations:
        assert source.catalog_acknowledgement(row["consumer"]) == target.catalog_acknowledgement(row["consumer"]) == dict(row)
    for read in (source.catalog_snapshot, target.catalog_snapshot, source.catalog_delta, target.catalog_delta):
        try:
            read("generation:0")
        except control.ControlContractError as error:
            assert error.code == "CATALOG_CURSOR_EXPIRED"
        else:
            raise AssertionError("已过期的游标没有被拒绝")
    print("代次、成员、页、增改、页、删除、页", results, "原 ACK", len(confirmations), flush=True)
    return current


def check_history(source, target):
    with source._connect() as db:
        jobs = db.execute("SELECT * FROM thesis_ledger_catalog_job ORDER BY updated_at, id").fetchall()
    counts = Counter()
    latest_failure = None
    for row in jobs:
        archived = target.get_catalog_job(row["id"])
        assert archived == source._job_payload(row)
        counts[archived["status"]] += 1
        if archived["status"] == "failed":
            latest_failure = (archived["id"], archived["error"]["code"])
    print("原运行 ID 回读", dict(counts), "最近失败", latest_failure, flush=True)


def prepare(snapshot, receipt):
    migrator = Path(__file__).with_name("migrate-provider-postgres.py")
    for flags in ([], ["--verify-only"], []):
        subprocess.run([sys.executable, "-B", str(migrator), str(snapshot), "--batch", "catalog", *flags], check=True)
    target = PostgresCatalogStore()
    with target._connect() as db:
        active = db.execute("SELECT id FROM thesis_ledger_catalog_job WHERE status IN ('pending','running')").fetchall()
    assert not active, "此受控场景需要无活动任务的隔离起点"
    row, created = target._claim_catalog_job("p2c-before-restart", scope="CN")
    assert created
    running = target._start_catalog_job(row["id"], row["owner"])
    saved = target._job_payload(running)
    assert saved["status"] == "running" and saved["leaseValid"]
    receipt.write_text(json.dumps(saved))
    print("重启前已领取", saved["id"], saved["leaseExpiresAt"], flush=True)


def check_recovery(target, running, current):
    old_id, old_owner = running["id"], running["owner"]
    expires = datetime.fromisoformat(running["leaseExpiresAt"])
    new_owner = "p2c-recovery"
    before = (expires - timedelta(microseconds=1)).isoformat()
    with patch.object(control, "_utc_now", return_value=before):
        assert target.get_catalog_job(old_id) == running
        assert target.recover_catalog_jobs(new_owner) == []
        assert target.trigger_catalog_job(owner=new_owner) == running
        assert target.execute_catalog_job(old_id, new_owner) == running
    with patch.object(control, "_utc_now", return_value=expires.isoformat()):
        queued = target.recover_catalog_jobs(new_owner)
        assert len(queued) == 1
        retry, owner = queued[0]
        assert retry != old_id and owner == new_owner
        assert target.recover_catalog_jobs(new_owner) == queued
        expired = target.execute_catalog_job(old_id, old_owner)
        assert expired["status"] == "timeout" and expired["error"]["code"] == control.CATALOG_JOB_LEASE_EXPIRED_CODE
        assert expired["error"]["requeued"] and expired["leaseExpiresAt"] == running["leaseExpiresAt"]
        assert target.catalog_snapshot()["generation"] == current["generation"]
        # 正式目录执行器启动时领回 pending ID，行情提供方只使用内置受控目录。
        worker = target._catalog_worker()
        try:
            worker._queue.join()
            result = target.get_catalog_job(retry)
            assert result["id"] == retry and result["owner"] == owner and result["status"] == "succeeded"
        finally:
            stop_catalog_worker(worker.database_path)
        assert target.recover_catalog_jobs(new_owner) == []
        assert target.get_catalog_job(old_id) == expired
        published = target.catalog_snapshot()
        assert published["generation"] == current["generation"] + 1 and published["checksum"] == result["checksum"]
        payload = {"contractVersion": 1, "consumer": control.CONSUMER_NAMESPACE, "requestId": "p2c-ack",
                   "generation": published["generation"], "checksum": published["checksum"]}
        ack = target.catalog_ack(payload)
        assert ack["acknowledged"] and target.catalog_acknowledgement(payload["consumer"])["cursor"] == published["cursor"]
        print("旧运行", old_id, "租约截止", expires.isoformat(), "超时原因", expired["error"]["code"],
              "恢复运行", retry, "新代次及确认", ack["cursor"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["prepare", "verify"])
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    with connect() as db:
        if not (os.environ.get("DSA_ISOLATED_MAIN_DB") and db.info.dbname == "dsa_fixture" and db.info.user == "dsa_fixture_app"):
            sys.exit("只允许隔离专库")
    os.environ["THESIS_LEDGER_FIXTURE_MODE"] = "true"
    if args.phase == "prepare":
        prepare(args.snapshot, args.receipt)
    else:
        source, target = FrozenControl(args.snapshot), PostgresCatalogStore()
        running = json.loads(args.receipt.read_text())
        with patch.object(control, "_utc_now", return_value=running["updatedAt"]):
            current = check_catalog(source, target)
            check_history(source, target)
        check_recovery(target, running, current)
