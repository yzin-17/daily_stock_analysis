"""用冻结的 5,225 只腾讯回执在隔离 PostgreSQL 复核两个连续标签。"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import secrets
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.tencent_minute_postgres import _REBUILD, connect, read_close_as_of
from src.services.thesis_ledger_minute_contract_v1 import MinutePoint

ZONE = ZoneInfo("Asia/Shanghai")
FULL = "20261204-1015-full"
CLOSES = tuple(datetime.fromisoformat(f"2026-12-04T{label}:00+08:00") for label in ("10:15", "10:20"))


def verify_chart(as_of):
    from api.thesis_ledger_chart_retained_minute import retained_minute_chart
    from api.thesis_ledger_tencent_screening import KEY, TARGET
    from src.services.thesis_ledger_control import ThesisLedgerControlStore
    from src.services.thesis_ledger_provider_runtime import ThesisLedgerProviderRuntime

    evidence = {}
    with TemporaryDirectory() as work:
        store = ThesisLedgerControlStore(str(Path(work) / "directory.db"))
        store.save_provider_config("tencent", {"requestId": "directory-replay", "enabled": True})
        selection = {k: TARGET[k] for k in ("providerId", "upstreamSource")}
        policy = store.apply_policy_v3({"contractVersion": 1, "consumer": "thesis-ledger",
            "requestId": "directory-replay", "revision": 1, "enabled": True,
            "routes": [{"key": KEY, "targets": [selection]}]})
        assert policy["effective"]["routes"][0]["targets"][0]["eligible"]
        runtime = ThesisLedgerProviderRuntime(store)
        for symbol in ("600036.SH", "002371.SZ", "001396.SZ", "301539.SZ"):
            body = retained_minute_chart(runtime, {"requestId": "directory-replay", "contractVersion": 1,
                "purpose": "interactive-chart", "routeKey": KEY, "routeTarget": TARGET, "symbol": symbol,
                "start": "2026-12-04", "end": "2026-12-04"}, as_of)
            assert body["provenance"] == {**TARGET, "effectivePolicyRevision": 1}
            assert body["sourcePriceBasis"]["adjustment"] == "none"
            labels = [bar["timestamp"][11:16] for bar in body["bars"]]
            assert labels == (["10:15", "10:20"] if symbol in ("600036.SH", "002371.SZ") else ["10:15"])
            evidence[symbol] = labels
    return evidence


def replay(root, out):
    checksums = {}
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        checksums[name] = digest

    def checked(name):
        data = (root / name).read_bytes()
        assert sha256(data).hexdigest() == checksums[name], name
        return data

    catalog = json.loads(checked(FULL + "/catalog.json"))
    codes = sorted(catalog["codes"])
    stocks = set(json.loads(checked(FULL + "/plan.json"))["symbols"])
    bj = json.loads(checked("bj-52.json"))
    assert catalog["generation"] == bj["generation"] == 52 and bj["upstream"] == 0
    assert len(codes) == len(set(codes)) == 5583 and len(stocks) == 5225
    assert set(bj["results"]) == set(codes) - stocks and set(bj["results"].values()) == {"not_covered"}

    batches = [(FULL + f"/round-{i}.jsonl", stocks) for i in range(1, 5)]
    target_plans = {}
    for time in ("1035", "1036"):
        folder = "followup-20261204-" + time
        plan = json.loads(checked(folder + "/plan.json"))
        target_plans[time] = next(c["needed"] for c in plan["cohorts"] if c["folder"] == FULL)
        batches.append((folder + "/rows.jsonl", set(plan["symbols"])))

    by_symbol = defaultdict(list)
    batch_end, costs = {}, {}
    for name, expected in batches:
        rows = [json.loads(line) for line in checked(name).splitlines()]
        assert len(rows) == len(expected) and {r["symbol"] for r in rows} == expected
        assert expected <= stocks
        for row in rows:
            by_symbol[row["symbol"]].append((name, row))
        batch_end[name] = datetime.fromtimestamp(max(r["end"] for r in rows), ZONE)
        costs[name] = len(rows)

    # 冻结回执只导入空的隔离库，批量载入后用生产确认 SQL 逐证券重建观察状态。
    with connect() as db, db.cursor() as cursor:
        assert not cursor.execute("SELECT 1 FROM tencent_stock_five_minute_observations LIMIT 1").fetchone()
        with cursor.copy("""COPY tencent_stock_five_minute_observations
                (symbol, observed_at, latest_label, closed_at, ohlc) FROM STDIN""") as stream:
            for symbol, samples in by_symbol.items():
                for name, row in samples:
                    stamp = datetime.fromtimestamp(row["end"], ZONE)
                    latest = datetime.fromisoformat(row["last"]) if row.get("last") else None
                    for closed in (CLOSES[:1] if name.endswith("/round-1.jsonl") else CLOSES):
                        prices = row.get("bars", {}).get(closed.strftime("%H:%M"))
                        if prices is not None:
                            assert row["convention"] == "source-native" and latest >= closed
                            MinutePoint(timestamp=closed.isoformat(), open=prices[0], high=prices[1],
                                        low=prices[2], close=prices[3], volume=None, amount=None, complete=prices[4])
                            assert prices[4] is None
                        stream.write_row((symbol, stamp, latest, closed, prices[:4] if prices is not None else None))
        cursor.execute("ANALYZE tencent_stock_five_minute_observations")
        cursor.executemany(_REBUILD, ((s, list(CLOSES), s) for s in sorted(stocks)))
    with connect() as db:
        rows = db.execute("""
            SELECT symbol, closed_at, observed_at, first_seen_at, confirmed_at, ohlc
            FROM tencent_stock_five_minute_observations ORDER BY symbol, closed_at, observed_at
        """).fetchall()
    assert len(rows) == 2 * sum(costs.values()) - len(stocks)
    history = defaultdict(list)
    for row in rows:
        history[row["symbol"], row["closed_at"]].append(row)

    result = {"generation": 52, "universe": len(codes), "coveredMarket": len(stocks),
              "callsInReceipts": costs, "targetedPlans": target_plans, "labels": {}}
    with (out / "members.jsonl").open("w") as detail:
        for closed in CLOSES:
            label = closed.strftime("%H:%M")
            delays, missing = [], Counter()
            confirmed_by_batch, within, by_market = Counter(), Counter(), Counter()
            matches = first_round_missing = recovered_first_reads = 0
            for symbol in codes:
                entries = history[symbol, closed]
                first_seen = confirmed = reason = ohlc = None
                if symbol in stocks:
                    previous = None
                    version = None
                    # 按原始响应顺序独立检查每一个数据库状态，包括失败打断、价格修订和首见。
                    samples = by_symbol[symbol][CLOSES.index(closed):]
                    for (name, sample), saved in zip(samples, entries, strict=True):
                        at = datetime.fromtimestamp(sample["end"], ZONE)
                        prices = sample.get("bars", {}).get(label)
                        if prices is not None:
                            first_seen = first_seen or at
                            if prices[:4] != version:
                                version, confirmed = prices[:4], None
                        eligible = (prices is not None and at >= closed
                                    and datetime.fromisoformat(sample["last"]) > closed)
                        if eligible and previous == version and confirmed is None:
                            confirmed = at
                        previous = version if eligible else None
                        assert (saved["observed_at"], saved["confirmed_at"], saved["first_seen_at"]) == (
                            at, confirmed, first_seen)
                        if prices is not None:
                            assert list(map(float, saved["ohlc"])) == prices[:4]
                    own_row = by_symbol[symbol][CLOSES.index(closed)][1]
                    if label not in own_row.get("bars", {}):
                        first_round_missing += 1
                        recovered_first_reads += int(first_seen is not None)
                    if confirmed is None:
                        if first_seen is not None:
                            reason = "缺少连续两份合格同价观察"
                        elif own_row.get("todayCount") == 0:
                            reason = "最新原生行情早于当日"
                        elif own_row.get("code") == "invalid_response" and own_row.get("todayCount", 0) > 0:
                            reason = "当日原生记录未通过适配校验"
                        else:
                            reason = own_row.get("error", "缺少目标收线")
                    else:
                        ohlc = version
                        delays.append((confirmed - closed).total_seconds())
                        matches += int(ohlc[3] > ohlc[0])
                        by_market[symbol.split(".")[1]] += 1
                    def visible_at(cutoff):
                        latest = next((r for r in reversed(entries) if r["observed_at"] <= cutoff), None)
                        return latest is not None and latest["confirmed_at"] is not None

                    for name, end in batch_end.items():
                        confirmed_by_batch[name] += int(visible_at(end))
                    for minutes in (5, 10, 15):
                        within[minutes] += int(visible_at(closed + timedelta(minutes=minutes)))
                else:
                    reason = "北交所不在腾讯适配范围"
                if reason:
                    missing[reason] += 1
                detail.write(json.dumps(dict(symbol=symbol, closedAt=closed.isoformat(),
                    firstSeenAt=first_seen.isoformat() if first_seen else None,
                    confirmedAt=confirmed.isoformat() if confirmed else None, ohlc=ohlc, reason=reason),
                    ensure_ascii=False) + "\n")
            delays.sort()
            assert len(delays) + sum(missing.values()) == len(codes)
            result["labels"][label] = dict(evaluated=len(delays), matchedCloseAboveOpen=matches,
                byMarket=by_market, missing=missing, firstRoundMissing=first_round_missing,
                laterObserved=recovered_first_reads, byBatchEnd={k: confirmed_by_batch[k] for k in costs},
                withinMinutes={m: within[m] for m in (5, 10, 15)},
                delaySeconds={str(q): delays[ceil(len(delays)*q)-1] for q in (.5, .95, .99, 1)})

            # 用生产单根读取入口抽查双交易所的精确可见边界。
            for symbol in ("600036.SH", "002371.SZ"):
                saved = history[symbol, closed][-1]
                at = saved["confirmed_at"]
                assert read_close_as_of(symbol, closed, as_of=at-timedelta(microseconds=1))["status"] == "pending"
                ready = read_close_as_of(symbol, closed, as_of=at)
                assert (ready["confirmed_at"], ready["ohlc"]) == (at, saved["ohlc"])
    result["isolatedChartLabels"] = verify_chart(max(batch_end.values()))
    (out / "summary.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(result["labels"], ensure_ascii=False))


if __name__ == "__main__":
    if (os.getenv("DSA_POSTGRES_DB"), os.getenv("DSA_POSTGRES_HOST")) != ("dsa_fixture", "127.0.0.1"):
        raise SystemExit("需要仓库的隔离 DSA PostgreSQL 入口")
    os.environ["THESIS_LEDGER_DSA_SECRET_KEY"] = secrets.token_hex(32)
    inputs, output = map(Path, sys.argv[1:])
    output.mkdir(parents=True, exist_ok=True)
    replay(inputs, output)
