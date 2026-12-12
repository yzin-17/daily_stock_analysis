"""以只读快照校验 PostgreSQL 策略历史、有效准入、来源错误与受控换版。"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from frozen_control import FrozenControl, load_key_environment  # noqa: E402
from src.data.minute_postgres import connect  # noqa: E402
from src.data.provider_postgres import PostgresPolicyStore  # noqa: E402
from src.services.thesis_ledger_cache_route_epoch import route_cache_epoch  # noqa: E402
from src.services.thesis_ledger_control import (  # noqa: E402
    ControlContractError, PROVIDER_MANIFESTS, _provider_credential_revision_from_snapshot,
)
from src.services.thesis_ledger_provider_runtime import ThesisLedgerProviderRuntime  # noqa: E402


def check_admissions(source, target):
    old_runtime = ThesisLedgerProviderRuntime(source)
    new_runtime = ThesisLedgerProviderRuntime(target)
    now = datetime.now(timezone.utc).isoformat()
    states = Counter()
    current = 0
    bound = {}
    with source._connect() as db:
        rows = db.execute("SELECT * FROM thesis_ledger_route_admission_v3").fetchall()
    for row in rows:
        key = json.loads(row["route_key_json"])
        provider = row["provider_id"]
        pair = {"providerId": provider, "upstreamSource": row["upstream_source"]}
        args = dict(key=key, target=pair, consumer=row["consumer"], now=now)
        old = source.get_route_admission_v3(**args)
        new = target.get_route_admission_v3(**args)
        assert old and new == old
        snapshots = [None, None]
        if provider in PROVIDER_MANIFESTS:
            snapshots = [store.provider_credential_snapshot(provider) for store in (source, target)]
            assert snapshots[0] == snapshots[1]
        if old["credentialRevision"] != "not-required":
            assert all(snapshots)
            bindings = [_provider_credential_revision_from_snapshot(s) for s in snapshots]
            assert bindings[0] and bindings[0] == bindings[1]
            bound[provider] = bindings[0] == old["credentialRevision"]
        old_match = old_runtime._current_market_v3_admission(key, pair, credential_snapshot=snapshots[0])
        new_match = new_runtime._current_market_v3_admission(key, pair, credential_snapshot=snapshots[1])
        assert new_match == old_match
        states[new["admissionState"]] += 1
        current += new_match is not None
    return dict(states), current, bound


def verify(path):
    source, target = FrozenControl(path), PostgresPolicyStore()
    with source._connect() as db:
        historical = db.execute("SELECT * FROM thesis_ledger_policy_history ORDER BY consumer, revision").fetchall()
        health = db.execute("SELECT * FROM thesis_ledger_provider_health").fetchall()
    for row in historical:
        assert target.policy_history_revision(row["consumer"], row["revision"]) == dict(row)
    projection = target.policy_projection_v3()
    original = source.policy_projection_v3()
    # 生效投影每次查询时创建 appliedAt。历史表中的原冻结时刻已逐行对账。
    for obj in (projection, original):
        obj["effective"].pop("appliedAt")
    assert original == projection
    policy = original["desired"]
    consumer, revision = policy["consumer"], policy["revision"]
    errors = []
    for row in health:
        prefix = ":".join((consumer, row["provider_id"], row["capability"], row["instrument_type"]))
        scope = row["scope_key"]
        assert scope == prefix or scope.startswith(prefix + ":")
        upstream = scope[len(prefix) + 1:] or None
        fields = (row["provider_id"], row["capability"], row["instrument_type"])
        assert target.health(*fields, upstream_source=upstream) == source.health(*fields, upstream_source=upstream) == dict(row)
        if row["error_code"]:
            errors.append((scope, row["error_code"], row["checked_at"]))
    states, usable, bound = check_admissions(source, target)
    old = target.policy_history_revision(consumer, revision)
    assert old == source.policy_history_revision(consumer, revision)
    assert target.policy_history_revision(consumer + "-fixture", revision) is None
    key = policy["routes"][0]["key"]
    assert route_cache_epoch(source, key, revision) == route_cache_epoch(target, key, revision)
    next_policy = {**policy, "requestId": "p2b-isolated-next", "revision": revision + 1, "enabled": not policy["enabled"]}
    result = target.apply_policy_v3(next_policy)
    assert not result["idempotent"] and result["desired"] == next_policy
    assert target.apply_policy_v3(next_policy)["idempotent"]
    try:
        target.apply_policy_v3(policy)
    except ControlContractError as error:
        assert error.code == "STALE_REVISION"
    else:
        raise AssertionError("隔离写入未拒绝旧修订")
    reopened = PostgresPolicyStore()
    assert reopened.policy_projection_v3()["desired"] == next_policy
    assert reopened.policy_history_revision(consumer, revision) == old
    new = reopened.policy_history_revision(consumer, revision + 1)
    assert json.loads(new["effective_json"]) == result["effective"]
    assert route_cache_epoch(reopened, key, revision + 1) == revision + 1
    print(json.dumps({"consumer": consumer, "historical": len(historical), "routes": len(policy["routes"]),
                      "oldRevision": revision, "newRevision": new["revision"], "admissionStates": states,
                      "runtimeMatches": usable, "credentialBindings": bound, "health": len(health),
                      "errors": len(errors), "latestError": max(errors, key=lambda e: e[2]) if errors else None},
                     ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["import", "verify"])
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--key-env", type=Path)
    args = parser.parse_args()
    with connect() as db:
        if not (os.environ.get("DSA_ISOLATED_MAIN_DB") and db.info.dbname == "dsa_fixture" and db.info.user == "dsa_fixture_app"):
            sys.exit("此业务验收只允许隔离专库")
    migrator = str(Path(__file__).with_name("migrate-provider-postgres.py"))
    for batch in ("provider", "policy"):
        cmd = [sys.executable, "-B", migrator, str(args.snapshot), "--batch", batch]
        if args.phase == "verify":
            subprocess.run([*cmd, "--verify-only"], check=True)
        subprocess.run(cmd, check=True)
    if args.phase == "verify":
        if args.key_env:
            load_key_environment(args.key_env)
        verify(args.snapshot)
