"""比较两种存储的实际监测路由，并跨进程复读一次并发缺口检查的资料和覆盖。"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from importlib import import_module
from itertools import combinations
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sys
from threading import Event
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from api.thesis_ledger_rule_monitor import router  # noqa: E402
from data_provider.thesis_ledger_sources.local_materials import origin_candidates  # noqa: E402
from src.data.rule_monitor_postgres import PostgresRuleMonitorStore  # noqa: E402
from src.services import local_rule_demand_refresh as demand  # noqa: E402
from src.services.local_rule_coverage_store import RuleCoverageStore  # noqa: E402
from src.services.rule_monitor_fetch import document_digest  # noqa: E402
from src.services.rule_monitor_registry import Source  # noqa: E402
from src.services.rule_monitor_runtime import RuleMonitorRuntime  # noqa: E402
from src.services.thesis_ledger_capability_contracts import CapabilityContractError, ReadContext  # noqa: E402
from src.services.thesis_ledger_public_fees_contract_v1 import FeeRequest  # noqa: E402

migration = import_module("migrate-provider-postgres")
FrozenMonitor = import_module("verify-monitor-postgres").FrozenMonitor
ROOT = "/api/v1/thesis-ledger/control/rule-monitor"
URL = "https://www.sse.com.cn/p3b-controlled-fees"
DAY = "2026-12-02"


def client(store):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.rule_monitor = RuleMonitorRuntime(store)
    return TestClient(app, headers={"Authorization": "Bearer " + os.environ["THESIS_LEDGER_CONTROL_TOKEN"]})


def get(api, endpoint="", **params):
    response = api.get(ROOT + endpoint, params=params)
    response.raise_for_status()
    return response.json()


def compare_original(old, pg):
    with client(old) as src, client(pg) as dst:
        def compare(endpoint="", **params):
            original = get(src, endpoint, **params)
            assert get(dst, endpoint, **params) == original, (endpoint, params)
            return original

        compare()
        with old.connection() as db:
            groups = {(r["kind"], r["identity"]): [] for r in db.execute("SELECT kind,identity FROM latest")}
            for row in db.execute("SELECT * FROM versions ORDER BY kind,identity,first_seen,digest"):
                groups.setdefault((row["kind"], row["identity"]), []).append(row["digest"])
        snapshots, diffs = Counter(), Counter()
        for (kind, identity), hashes in groups.items():
            key = dict(kind=kind, identity=identity)
            compare("/versions", **key)
            for digest in hashes:
                body = compare("/version", **key, contentHash=digest)["snapshot"]
                snapshots[body["reason"] or body["status"]] += 1
            for base, target in combinations(hashes, 2):
                diff = compare("/version", **key, contentHash=target, baseHash=base)["comparison"]
                diffs[diff["reason"] or diff["status"]] += 1
        print("资料身份", len(groups), "快照", dict(snapshots), "版本差异", dict(diffs))
        for issues in (False, True):
            offset, failures = 0, Counter()
            while True:
                page = compare("/history", offset=offset, limit=7, issuesOnly=issues)
                for job in page["items"]:
                    failures.update(f["errorCode"] for f in job["failures"])
                offset += len(page["items"])
                if offset >= page["total"]:
                    break
            print("问题历史" if issues else "全部历史", offset, dict(failures))


def compare_original_coverage(old, pg):
    with old.connection() as db:
        if not db.execute("PRAGMA table_info(rule_material_coverage_v1)").fetchone():
            return  # 旧 SQLite 在首次覆盖查询时才创建此表，迁移已核对目标为空。
        keys = db.execute("SELECT identity,pack_hash FROM rule_material_coverage_v1").fetchall()
    for row in keys:
        key = (row["identity"], row["pack_hash"])
        assert RuleCoverageStore(old).read(*key) == RuleCoverageStore(pg).read(*key)


def exercise_gap(pg, phase, receipt):
    key = {"kind": "data", "market": "CN", "assetType": "STOCK", "capability": "HISTORICAL_PUBLIC_FEES"}
    source, binding = origin_candidates(key)[0]
    identity = source.provider_id + "/" + binding.upstream_source
    original = json.loads(demand.materials.material_path(source, binding).read_bytes())
    doc = document_digest(("<main>" + "受控资料用于核对本轮收费覆盖与正文回读。\0" * 10 + "</main>").encode(), "text/html")
    original["refreshBaseline"] = {URL: doc["contentHash"]}
    for ref in original["sourceDocuments"]:
        ref["url"] = URL
    raw = demand.MaterialBytes(original)
    digest = sha256(raw.read_bytes()).hexdigest()
    registered = Source(identity, "CN", "受控资料", original["datasetId"], digest,
                        ({"id": "check", "title": "受控正文", "url": URL},),
                        {"text": raw.read_text(), "format": "json", "reason": None})
    query = FeeRequest.model_validate(dict(contractVersion=1, consumer="thesis-ledger", requestId="p3b",
        symbol="600036.SH", routeKey=key, routeTarget=dict(providerId="local-materials", upstreamSource="local-materials",
        routeIndex=0), range=dict(start=DAY, end=DAY)))
    context = ReadContext(None, database_path=str(receipt.parent / "fixture"), timeout_seconds=10,
                          control_epoch=(3, 2), publish_guard=lambda: True)
    calls = []
    started, release = Event(), Event()

    async def fetch(url, **kwargs):
        calls.append(url)
        assert phase == "prepare" and url == URL
        started.set()
        assert release.wait(8)
        return doc

    def runtime(_):
        return RuleMonitorRuntime(pg, registry=lambda: {identity: registered}, fetch=fetch)

    def read():
        return demand.refresh_selection([(source, binding)], query, context)[2]

    with patch.object(demand.materials, "material_path", return_value=raw), patch.object(
            demand, "create_rule_monitor_runtime", runtime):
        if phase == "prepare":
            with ThreadPoolExecutor(max_workers=1) as pool:
                first = pool.submit(read)
                try:
                    assert started.wait(8)
                    try:
                        read()
                    except CapabilityContractError as error:
                        assert error.diagnostics["ruleRefresh"] == "refresh_in_progress"
                    else:
                        raise AssertionError("并发缺口请求未读到进行中的检查")
                finally:
                    release.set()
                material = first.result()
            assert read() == material and calls == [URL]
        else:
            material = read()
            assert calls == []

    evidence = material["coverageVerification"]
    job = evidence["jobId"]
    assert material["coverage"]["end"] == DAY and evidence["documents"] == {URL: doc["contentHash"]}
    with pg.connection() as db:
        rows = db.execute("SELECT pack_hash FROM rule_material_coverage_v1 WHERE identity=?", (identity,)).fetchall()
    records = [RuleCoverageStore(pg).read(identity, row["pack_hash"]) for row in rows]
    saved, = [r for r in records if json.loads(r["evidence"]).get("jobId") == job]
    assert json.loads(saved["material"]) == material and saved["outcome"] == "unchanged"
    with client(pg) as api:
        run = get(api, "/checks/" + job)["run"]
        assert run["status"] == "succeeded" and run["counts"]["documents"] == 1
        for kind, name, sha, body in (("document", URL, doc["contentHash"], doc["snapshot"]["text"]),
                                     ("pack", identity, digest, raw.read_text())):
            result = get(api, "/version", kind=kind, identity=name, contentHash=sha)
            assert result["snapshot"]["text"] == body and result["snapshot"]["status"] == "available"
        count = get(api, "/history", limit=1)["total"]
    result = dict(job=job, document=doc["contentHash"], pack=digest, runs=count,
                  coverage=sha256(json.dumps(saved, sort_keys=True).encode()).hexdigest())
    print(phase, job, "资料摘要", result["document"], "总轮数", count, "覆盖至", DAY, "抓取次数", len(calls))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["prepare", "read"])
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    if (not __debug__ or os.getenv("DSA_ISOLATED_MAIN_DB") != "ledger_fixture"
            or os.getenv("DSA_POSTGRES_DB") != "dsa_fixture" or os.getenv("DSA_POSTGRES_HOST") != "127.0.0.1"):
        parser.error("请通过 infra 隔离专库入口以正常 Python 模式运行")
    os.environ["THESIS_LEDGER_CONTROL_TOKEN"] = token_urlsafe()
    old = FrozenMonitor(args.snapshot)
    if args.phase == "prepare":
        migration.migrate(args.snapshot, batch="monitor")
        print("四表逐字段对账", migration.migrate(args.snapshot, batch="materials"))
        migration.migrate(args.snapshot, batch="materials")
        migration.migrate(args.snapshot, batch="materials", verify_only=True)
    pg = PostgresRuleMonitorStore(clock=lambda: datetime.fromisoformat(DAY + "T12:00:00+08:00").timestamp())
    if args.phase == "prepare":
        compare_original(old, pg)
    compare_original_coverage(old, pg)
    result = exercise_gap(pg, args.phase, args.receipt)
    with old.connection() as db:
        assert result["runs"] == db.execute("SELECT count(*) FROM runs").fetchone()[0] + 1
    if args.phase == "prepare":
        args.receipt.write_text(json.dumps(result))
    else:
        assert result == json.loads(args.receipt.read_text())
