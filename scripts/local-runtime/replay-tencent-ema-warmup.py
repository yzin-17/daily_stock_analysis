"""将真实观察按原时刻载入隔离专库，保存分时点的预热对账后运行 Server 验收。"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.tencent_minute_postgres import _REBUILD, connect

ZONE = ZoneInfo("Asia/Shanghai")
DAY = "2026-12-04"


def labels(day, first, count):
    start = datetime.fromisoformat(f"{day}T{first}:00+08:00")
    return [start + timedelta(minutes=5 * i) for i in range(count)]


# 前 12 根跨过前一交易日的收盘。两根目标分别有 20、21 根连续前值可供预热。
SLOTS = labels("2026-12-03", "14:05", 12) + labels(DAY, "09:35", 10)


def archived(root):
    hashes = {}
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        hashes[name] = digest
    for name, digest in sorted(hashes.items()):
        if not name.endswith(".jsonl") or ("round-" not in name and not name.endswith("/rows.jsonl")):
            continue
        raw = (root / name).read_bytes()
        assert sha256(raw).hexdigest() == digest
        plan_file = Path(name).with_name("plan.json")
        plan_raw = (root / plan_file).read_bytes()
        assert sha256(plan_raw).hexdigest() == hashes[str(plan_file)]
        plan = json.loads(plan_raw)
        day = plan.get("day") or f"2026-12-{name[6:8]}"
        times = plan["labels"]
        if "round-" in name:
            times = times[:int(Path(name).stem.split("-")[-1])]
        first = datetime.fromisoformat(f"{day}T{min(times)}:00+08:00") - timedelta(minutes=25)
        last = datetime.fromisoformat(f"{day}T{max(times)}:00+08:00")
        relevant = [s for s in SLOTS if first <= s <= last]
        for line in raw.splitlines():
            r = json.loads(line)
            if r.get("skipped"):
                continue
            bars = r.get("bars", {})
            if bars:
                assert r["convention"] == "source-native" and all(v[4] is None for v in bars.values())
            yield r["symbol"], datetime.fromtimestamp(r["end"], ZONE), r.get("last"), [
                (s, bars[s.strftime("%H:%M")][:4] if s.strftime("%H:%M") in bars else None) for s in relevant]


def captured(out, codes):
    for f in sorted(out.glob("warmup-*.jsonl.gz")):
        seen = set()
        with gzip.open(f, "rt") as lines:
            for line in lines:
                r = json.loads(line)
                start, end = r.get("dates", ("2026-12-03", DAY))
                identity = (r["symbol"], start, end)
                assert r["symbol"] in codes and identity not in seen
                seen.add(identity)
                stamp = datetime.fromisoformat(r["end"])
                assert stamp > SLOTS[-1]
                bars = r.get("bars", {})
                yield r["symbol"], stamp, r.get("last"), [(s, bars.get(s.isoformat())) for s in SLOTS if start <= s.date().isoformat() <= end]
        if f.name in ("warmup-1.jsonl.gz", "warmup-2.jsonl.gz"):
            assert {s for s, _, _ in seen} == codes


def prepare(root, out):
    catalog_path = "20261204-1015-full/catalog.json"
    catalog_raw = (root / catalog_path).read_bytes()
    assert f"{sha256(catalog_raw).hexdigest()}  {catalog_path}" in (root / "SHA256SUMS").read_text().splitlines()
    catalog = json.loads(catalog_raw)
    codes = {s for s in catalog["codes"] if not s.endswith(".BJ")}
    assert catalog["generation"] == 52 and len(codes) == 5225
    with connect() as db, db.cursor() as cur:
        assert not cur.execute("SELECT 1 FROM tencent_stock_five_minute_observations LIMIT 1").fetchone()
        with cur.copy("""COPY tencent_stock_five_minute_observations
                    (symbol,observed_at,latest_label,closed_at,ohlc) FROM STDIN""") as stream:
            for batch in (archived(root), captured(out, codes)):
                for symbol, stamp, latest, rows in batch:
                    assert symbol in codes
                    for slot, prices in rows:
                        if prices is not None:
                            assert latest and slot <= datetime.fromisoformat(latest)
                        stream.write_row((symbol, stamp, latest, slot, prices))
        cur.execute("ANALYZE tencent_stock_five_minute_observations")
        cur.executemany(_REBUILD, ((s, SLOTS, s) for s in sorted(codes)))

    results = {}
    with connect() as db:
        last = db.execute("SELECT max(observed_at) AS t FROM tencent_stock_five_minute_observations").fetchone()["t"]
        for clock in [*SLOTS[-2:], last]:
            records = db.execute("""
                SELECT DISTINCT ON (symbol,closed_at) symbol,closed_at,confirmed_at,ohlc FROM
                  tencent_stock_five_minute_observations WHERE observed_at<=%s ORDER BY symbol,closed_at,observed_at DESC
                """, (clock,)).fetchall()
            confirmed = defaultdict(dict)
            for r in records:
                if r["confirmed_at"] is not None:
                    confirmed[r["symbol"]][r["closed_at"]] = r["confirmed_at"]
            prices = {}
            for r in db.execute("""SELECT symbol,closed_at,observed_at,ohlc FROM tencent_stock_five_minute_observations
                                     WHERE observed_at=confirmed_at AND observed_at<=%s""", (clock,)):
                if confirmed[r["symbol"]].get(r["closed_at"]) == r["observed_at"]:
                    prices[r["symbol"], r["closed_at"]] = r["ohlc"][3]
            by_close = {}
            cutoff = clock.astimezone(ZONE).isoformat()
            for target in SLOTS[-2:]:
                if target > clock:
                    continue
                counts = Counter(warmBeforeClose=0, targetConfirmed=0, canCalculate=0, matched=0)
                members = {}
                for s in sorted(codes):
                    window = []
                    for slot in SLOTS[:SLOTS.index(target)]:
                        if slot in confirmed[s]:
                            window.append(prices[s, slot])
                        else:
                            window.clear()
                    warm = len(window) >= 20
                    counts["warmBeforeClose"] += warm
                    counts["targetConfirmed"] += target in confirmed[s]
                    ema = None
                    if len(window) >= 19 and target in confirmed[s]:
                        bars = [*window, prices[s, target]]
                        ema = sum(bars[:20]) / 20
                        for price in bars[20:]:
                            ema += (price - ema) * Decimal(2) / 21
                        counts["canCalculate"] += 1
                        counts["matched"] += prices[s, target] > ema
                    members[s] = dict(previousBars=len(window), confirmedAt=confirmed[s][target].isoformat()
                                      if target in confirmed[s] else None, ema=str(ema) if ema is not None else None)
                key = target.strftime("%H%M")
                by_close[key] = dict(counts)
                if clock == last:
                    with gzip.open(out / f"prepared-{key}.json.gz", "wt") as f:
                        json.dump(members, f)
            results[cutoff] = by_close
    (out / "warmup-summary.json").write_text(json.dumps(results, indent=2))
    print(json.dumps(results), flush=True)


if __name__ == "__main__":
    if os.getenv("DSA_POSTGRES_DB") != "dsa_fixture" or os.getenv("DSA_POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("需要仓库的隔离 DSA 专库")
    root, out = map(Path, sys.argv[1:3])
    prepare(root, out)
    if sys.argv[3:4] == ["--"]:
        subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("with-tencent-tracking-replay.py")),
                        str(out), "--", *sys.argv[4:]], check=True)
