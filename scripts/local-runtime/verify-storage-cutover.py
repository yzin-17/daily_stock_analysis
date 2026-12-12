"""在隔离专库执行中断、重跑、业务切换、停写导出与 SQLite 回退。"""

import argparse
from contextlib import contextmanager, ExitStack
from datetime import date
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from api.data_app import create_app  # noqa: E402
from api import thesis_ledger as api  # noqa: E402
from frozen_control import FrozenControl, load_key_environment  # noqa: E402
from src.data.fx_rate_repository import FxRateRepository  # noqa: E402
from src.data.fx_rate_postgres import PostgresFxRateRepository  # noqa: E402
from src.data.minute_postgres import connect, write_window  # noqa: E402
from src.data.provider_postgres import PostgresCatalogStore  # noqa: E402
from src.data.rule_monitor_postgres import PostgresRuleMonitorStore  # noqa: E402
from src.services import fx_rate_service, thesis_ledger_provider_runtime as providers  # noqa: E402
from src.services.thesis_ledger_control import ThesisLedgerControlStore  # noqa: E402
from src.services.rule_monitor_store import RuleMonitorStore  # noqa: E402
from src.services.rule_monitor_runtime import RuleMonitorRuntime  # noqa: E402
import sqlite_cutover_delta as delta  # noqa: E402

migration = import_module("migrate-provider-postgres")
monitor = import_module("verify-monitor-postgres")
fx = import_module("verify-fx-postgres")
KEY = dict(kind="bar", market="HK", assetType="STOCK", capability="MINUTE_BAR", timeframe="5m", adjustment="none")
PIN = dict(providerId="futu", upstreamSource="futu", routeIndex=0)
D1 = "screening-input-d1/2026-11-30-c52f84a5-ea27-4577-95c8-48a784339ebe.json"
G1 = "strategy-screening-g1-20261201/run-chYoPu/raw-bars-00941.HK.json"
BASE_URL = "/api/v1/thesis-ledger"


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def minute_window(directory, new=False):
    source = ROOT.parent / "thesis-ledger/var/acceptance" / (G1 if new else D1)
    expected = "7a381289ed72b7fba42baa20d9138673f0e5e32466ae81aa5b062978888fcfac" if new else import_module("verify-minute-postgres").FIRST_SHA
    saved = directory / source.name
    if not saved.exists():
        shutil.copyfile(source, saved)
    raw = saved.read_bytes()
    assert sha256(raw).hexdigest() == expected
    data = json.loads(raw)
    if not new:
        return data["response"]
    ctx = data["chartContextV3"]
    return dict(symbol=data["identity"]["symbol"], routeKey=KEY, bars=data["points"],
                sourcePriceBasis=ctx["sourcePriceBasis"], timestampConvention=ctx["timestampConvention"],
                session=ctx["session"], provenance=data["provenance"], inputFingerprint=ctx["acquisitionFingerprint"])


@contextmanager
def application(directory, backend):
    stock, auxiliary = directory / delta.STOCK, directory / delta.MONITOR
    if backend == "postgres":
        control, store, rates = PostgresCatalogStore(), PostgresRuleMonitorStore(), PostgresFxRateRepository
    elif backend == "frozen":
        control, store = FrozenControl(stock), monitor.FrozenMonitor(auxiliary)
        def rates():
            return fx.FrozenFxRates(stock)
    elif backend == "sqlite":
        control, store = ThesisLedgerControlStore(str(stock)), RuleMonitorStore(auxiliary)
        def rates():
            return FxRateRepository(str(stock))
    else:
        raise ValueError("未知存储")
    runtime = providers.ThesisLedgerProviderRuntime(control)
    app = create_app()
    app.state.rule_monitor = RuleMonitorRuntime(store)
    # 只装配仓储。经认证的正式路由、资格校验、数据读取和投影按应用代码执行。
    with ExitStack() as stack:
        stack.enter_context(patch.object(api, "_control_store", return_value=control))
        stack.enter_context(patch.object(providers, "get_thesis_ledger_runtime", return_value=runtime))
        stack.enter_context(patch.object(fx_rate_service, "FxRateRepository", rates))
        cache = stack.enter_context(patch.object(fx_rate_service, "_fetch_yahoo_rate", side_effect=AssertionError))
        client = TestClient(app)
        stack.callback(client.close)
        yield client
        cache.assert_not_called()


def request(client, endpoint, body=None, **params):
    token = os.environ["THESIS_LEDGER_CONTROL_TOKEN" if endpoint.startswith("/control/") else "THESIS_LEDGER_DSA_TOKEN"]
    kwargs = dict(headers={"Authorization": "Bearer " + token}, params=params)
    response = (client.get(BASE_URL + endpoint, **kwargs) if body is None else
                client.post(BASE_URL + endpoint, json=body, **kwargs))
    if response.status_code != 200:
        raise ValueError(f"{endpoint} HTTP {response.status_code}: {response.text[:240]}")
    return response.json()


def business_reads(client, window, old_job):
    policy = request(client, "/control/policies/effective")["projection"]["effective"]
    policy.pop("appliedAt")
    capabilities = request(client, "/control/routes/capabilities", contractVersion=1)
    assert capabilities["integrity"] == "complete"
    permissions = [e for e in capabilities["entries"] if e.get("accountAccess", {}).get("persisted")]
    assert permissions
    catalog = request(client, "/catalog/snapshot")
    fx_row = rates(client, "2026-10-16")
    assert fx_row["available"] and fx_row["provider"] == "yfinance"
    old = request(client, "/control/rule-monitor/checks/" + old_job)["run"]
    bars = chart(client, window)
    result = dict(revision=policy["revision"], policy=digest(policy), permissions=digest(permissions),
                  permissionCount=len(permissions), cursor=catalog["cursor"], members=len(catalog["items"]),
                  catalog=digest(catalog["items"]), fx=fx_row, oldRun=old, minute=digest(bars))
    print("业务回读", result["revision"], result["permissionCount"], result["cursor"], result["members"],
          fx_row["rate"], old_job, len(bars), flush=True)
    return result


def rates(client, day):
    rows = request(client, "/market/fx-rates", baseCurrency="CNY", currencies="USD", asOf=day)["rates"]
    return next(row for row in rows if row["fromCurrency"] == "USD")


def chart(client, window):
    bars = window["bars"]
    day = bars[-1]["timestamp"][:10]
    data = request(client, "/market/chart-bars", dict(contractVersion=1, purpose="interactive-chart", requestId="p4a",
                   symbol=window["symbol"], routeKey=KEY, routeTarget=PIN, start=day, end=day,
                   screeningAsOf=window["sourcePriceBasis"]["observedAt"]))
    assert data["bars"] == bars and data["timestampConvention"] == window["timestampConvention"]
    return data["bars"]


def interrupt(base):
    migration.migrate(base / delta.STOCK, batch="provider")

    @contextmanager
    def stop_before_commit():
        with connect() as db:
            yield db
            assert db.execute("SELECT count(*) AS n FROM thesis_ledger_policy_history").fetchone()["n"] > 0
            print("策略批全部写入并在事务内完成对账，进程于提交前中断", flush=True)
            os._exit(73)

    with patch.object(migration, "connect", stop_before_commit):
        migration.migrate(base / delta.STOCK, batch="policy")


def cutover(root):
    base = root / "base"
    delta.source_files(base)
    first, new = minute_window(root), minute_window(root, True)
    assert write_window(first, exchange="XHKG") == 66
    with delta.frozen(base / delta.MONITOR) as db:
        old_job, = db.execute("SELECT id FROM runs WHERE status='partial' ORDER BY created DESC LIMIT 1").fetchone()
    with application(base, "frozen") as client:
        original = business_reads(client, first, old_job)

    child = subprocess.run([sys.executable, "-B", __file__, "interrupt", str(root)])
    assert child.returncode == 73
    migration.migrate(base / delta.STOCK, batch="provider", verify_only=True)
    with connect() as db:
        for table in migration.BATCHES["policy"]:
            assert db.execute("SELECT count(*) AS n FROM " + table).fetchone()["n"] == 0
    for name, batches in delta.GROUPS.items():
        for batch in batches:
            migration.migrate(base / name, batch=batch)
            migration.migrate(base / name, batch=batch, verify_only=True)
    import_module("verify-provider-postgres").verify_snapshot(base / delta.STOCK)
    job = str(uuid4())
    day = date(2026, 12, 2)
    with application(base, "postgres") as client:
        assert business_reads(client, first, old_job) == original
        prior = request(client, "/control/rule-monitor/history", limit=1)["total"]
        PostgresFxRateRepository().save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=day,
                                               rate=7.125, source="p4a-controlled")
        run = request(client, "/control/rule-monitor/checks", dict(version="rule-source-monitor-v1", requestId=job,
                      sourceIds=["official-rules/cn-stock-auction-fees"]))["run"]
        store = PostgresRuleMonitorStore()
        assert run["id"] == job and store.claim("p4a-worker")["id"] == job
        assert store.finish(job, "p4a-worker", "p4a_controlled_failure")
        assert write_window(new, exchange="XHKG") == len(new["bars"])
        extra = incremental_reads(client, new, job, prior)
    (root / "writer.json").write_text(json.dumps(dict(original=original, extra=extra, oldJob=old_job, job=job, prior=prior)))
    print("隔离应用退出，写入端已关闭", job, flush=True)


def incremental_reads(client, window, job, prior):
    history = request(client, "/control/rule-monitor/history", limit=1)
    run = request(client, "/control/rule-monitor/checks/" + job)["run"]
    assert history["total"] == prior + 1 and run["errorCode"] == "p4a_controlled_failure" and run["status"] == "failed"
    quote = rates(client, "2026-12-02")
    assert quote["rate"] == 7.125 and quote["provider"] == "p4a-controlled"
    return dict(quote=quote, run=run, bars=digest(chart(client, window)))


def recover(root):
    journal = root / "changes.json"
    state = json.loads((root / "writer.json").read_text())
    first, new = minute_window(root), minute_window(root, True)
    changes = delta.preserve(root / "base", journal)
    checksum = sha256(journal.read_bytes()).hexdigest()
    delta.restore(root / "base", journal, root / "restored", checksum)
    assert sha256(journal.read_bytes()).hexdigest() == checksum
    with application(root / "restored", "sqlite") as client:
        assert business_reads(client, first, state["oldJob"]) == state["original"]
        assert incremental_reads(client, new, state["job"], state["prior"]) == state["extra"]
    print("恢复两库通过，增量封存", checksum, "变动表", [(k,len(v["writes"]),len(v["deletes"]))
          for k,v in changes["tables"].items() if v["writes"] or v["deletes"]], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["cutover", "recover", "interrupt"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if (not __debug__ or os.getenv("DSA_ISOLATED_MAIN_DB") != "ledger_fixture"
            or os.getenv("DSA_POSTGRES_DB") != "dsa_fixture" or os.getenv("DSA_POSTGRES_HOST") != "127.0.0.1"):
        parser.error("请通过 infra 隔离专库入口运行")
    os.umask(0o077)
    work = args.directory.resolve(strict=True)
    load_key_environment(ROOT.parent / "thesis-ledger-infra/.env")
    os.environ.update(DATABASE_PATH=str(work / "unused.db"), THESIS_LEDGER_CONTROL_TOKEN=secrets.token_hex(24),
                      THESIS_LEDGER_DSA_TOKEN=secrets.token_hex(24), THESIS_LEDGER_FIXTURE_MODE="false")
    if args.phase == "interrupt":
        interrupt(work / "base")
    elif args.phase == "cutover":
        cutover(work)
    else:
        recover(work)
