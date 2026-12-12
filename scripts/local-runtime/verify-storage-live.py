"""从正在运行的 DSA 和 Server 读回切换前后的同一批业务记录。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def request(path, body=None, *, client=None, **params):
    control = path.startswith("/control/")
    url = "http://127.0.0.1:8000/api/v1/thesis-ledger" + path
    if params:
        url += "?" + urlencode(params)
    token = os.environ["THESIS_LEDGER_CONTROL_TOKEN" if control else "THESIS_LEDGER_DSA_TOKEN"]
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if client is not None:
        response = client.request("GET" if body is None else "POST", url, headers=headers, json=body)
        response.raise_for_status()
        return response.json()
    with urlopen(Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers), timeout=90) as response:
        return json.load(response)


def reads(fetch=request):
    policy = fetch("/control/policies/effective")["projection"]["effective"]
    policy.pop("appliedAt", None)
    permissions = fetch("/control/routes/capabilities", contractVersion=1)
    assert permissions["integrity"] == "complete"
    entries = [entry["accountAccess"] for entry in permissions["entries"] if entry.get("accountAccess", {}).get("persisted")]
    catalog = fetch("/catalog/snapshot")
    rates = fetch("/market/fx-rates", baseCurrency="CNY", currencies="USD", asOf="2026-10-16")["rates"]
    fx = next(row for row in rates if row["fromCurrency"] == "USD")
    job = fetch("/control/rule-monitor/checks/00a890b8-6a6e-4acc-9911-0796e188945c")["run"]
    assert fx["available"] and entries and catalog["items"] and job["status"] == "partial"
    result = dict(revision=policy["revision"], policy=digest(policy), permissions=digest(entries), permissionCount=len(entries),
                  catalog=digest(catalog["items"]), cursor=catalog["cursor"], members=len(catalog["items"]),
                  fx=fx, monitor=dict(id=job["id"], status=job["status"], digest=digest(job)), minutes={}, screening={})
    for symbol in ("00700.HK", "00941.HK"):
        chart = fetch("/market/chart-bars", dict(contractVersion=1, purpose="interactive-chart", requestId="p4b-read",
                        symbol=symbol, routeKey=dict(kind="bar", market="HK", assetType="STOCK", capability="MINUTE_BAR",
                        timeframe="5m", adjustment="none"), routeTarget=dict(providerId="futu", upstreamSource="futu", routeIndex=0),
                        start="2026-12-01", end="2026-12-01", screeningAsOf="2026-12-02T00:00:00+08:00"))
        bars = chart["bars"]
        assert bars and all(bar["completionStatus"] == "complete" and bar["availableAt"] for bar in bars)
        result["minutes"][symbol] = dict(count=len(bars), digest=digest(bars), last=bars[-1], convention=chart["timestampConvention"])
    for run_id in ("47e52b3b-3c90-4cc8-af92-ae5a3a845c5d", "4734da21-54e2-4f9d-9d26-ceb6da63e823"):
        with urlopen("http://thesis-ledger:3000/api/v1/screening-runs/" + run_id, timeout=30) as response:
            run = json.load(response)
        assert run["id"] == run_id and run["version"] == 1 and run["coverage"]["evaluated"] == 2
        result["screening"][run_id] = dict(digest=digest(run), coverage=run["coverage"], version=run["version"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create-monitor", type=UUID)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    if args.preview:
        from functools import partial
        from fastapi.testclient import TestClient
        from api.data_app import create_app
        from src.data.minute_postgres import connect
        from src.data.storage_backend import postgres_active
        from src.data.rule_monitor_postgres import PostgresRuleMonitorStore
        from src.services.rule_monitor_runtime import RuleMonitorRuntime
        import time
        assert postgres_active()
        with connect() as db:
            assert db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
        app = create_app()
        class ExistingMonitor(PostgresRuleMonitorStore):
            def __init__(self):
                self.clock = time.time
                with self.connection() as db:
                    if db.execute("SELECT id FROM config WHERE id=1").fetchone() is None:
                        raise ValueError("专库缺少已迁入的监测配置")

        app.state.rule_monitor = RuleMonitorRuntime(ExistingMonitor())
        # 同一组认证路由在未开放服务端口时执行。只读连接，且不启动调度器。
        client = TestClient(app)
        try:
            print(json.dumps(reads(partial(request, client=client)), sort_keys=True))
        finally:
            client.close()
    elif args.create_monitor:
        job_id = str(args.create_monitor)
        # 此开发样本按停写点核实开放首笔验收写入前的真实差异。
        import sys
        import tempfile
        from src.data.storage_backend import activation, postgres_active
        assert postgres_active()
        sys.path.insert(0, str(Path.cwd() / "scripts/local-runtime"))
        from sqlite_cutover_delta import preserve
        marker = activation()
        base = marker.parent / "storage-migrations" / json.loads(marker.read_text())["migration"] / "base"
        with tempfile.TemporaryDirectory() as name:
            diff = preserve(base, Path(name) / "recheck.json")["tables"]
        changed = {k: len(v["writes"]) + len(v["deletes"]) for k, v in diff.items() if v["writes"] or v["deletes"]}
        job = request("/control/rule-monitor/checks", dict(version="rule-source-monitor-v1", requestId=job_id,
                      sourceIds=["official-rules/cn-stock-auction-fees"]))["run"]
        read = request("/control/rule-monitor/checks/" + job_id)["run"]
        assert read["id"] == job["id"] == job_id
        from src.data.minute_postgres import connect
        with connect() as db:
            row = db.execute("SELECT id, status, sources FROM rule_monitor.runs WHERE id=%s", (job_id,)).fetchone()
        assert row and row["id"] == job_id and json.loads(row["sources"]) == ["official-rules/cn-stock-auction-fees"]
        legacy = Path(os.environ["DATABASE_PATH"]).with_name("rule-source-monitor.sqlite")
        with closing(sqlite3.connect(legacy.as_uri() + "?mode=ro", uri=True)) as old:
            assert not old.execute("SELECT 1 FROM runs WHERE id=?", (job_id,)).fetchone()
        print(json.dumps(dict(id=read["id"], status=read["status"], postgresStatus=row["status"], sqliteRows=0, changesBeforeSample=changed)))
    else:
        print(json.dumps(reads(), sort_keys=True))
