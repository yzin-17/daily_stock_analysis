"""为 M6 冻结名单采集同来源预热。每份响应保留独立观察时刻，可续跑。"""
from hashlib import sha256
import gzip
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from data_provider.tencent_intraday import fetch_minute_payload, project_payload, read_minute
from src.services.thesis_ledger_capability_contracts import ReadContext
from src.services.thesis_ledger_minute_contract_v1 import MinuteRequest, correlate


def exact_window(query, context):
    # 整日窗口有坏行时，只验证所需的连续区间和原响应中随后的一根。
    payload = fetch_minute_payload(query, context)
    identity = query.symbol[-2:].lower() + query.symbol[:6]
    try:
        security = payload["data"][identity]
        native = security["m5"]
        timestamps = [datetime.strptime(r[0], "%Y%m%d%H%M") for r in native]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("腾讯响应缺少证券或原生五分钟标签") from exc
    if not timestamps or timestamps != sorted(set(timestamps)):
        raise ValueError("腾讯原生标签缺失、重复或乱序")
    lower, upper = datetime(2026, 12, 3, 14, 5), datetime(2026, 12, 4, 10, 20)
    window = [r for r, t in zip(native, timestamps) if lower <= t <= upper]
    witness = next((r for r, t in zip(native, timestamps) if t > upper), None)
    if witness:
        window.append(witness)
    narrowed = {**payload, "data": {**payload["data"], identity: {**security, "m5": window}}}
    result = project_payload(narrowed, query)
    correlate(query, result, {"upstreamSource": "tencent"})
    return result, sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def capture(job, *, exact):
    symbol, start, end = job
    if stopped.is_set():
        return None
    query = MinuteRequest(symbol=symbol, instrument_type="STOCK", timeframe="5m", start=start, end=end)
    try:
        context = ReadContext(adapter=None, timeout_seconds=6)
        if exact:
            result, digest = exact_window(query, context)
        else:
            result, digest = read_minute(query, context), None
        finish = datetime.now(timezone.utc)
        assert result.symbol == symbol and result.timestampConvention == "source-native" and result.source == "tencent"
        values = {r.timestamp: [r.open, r.high, r.low, r.close] for r in result.rows}
        return dict(symbol=symbol, dates=[start, end], rawSha256=digest, end=finish.isoformat(), last=result.rows[-1].timestamp, bars=values)
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        response = getattr(exc, "response", None)
        status = response.status_code if response is not None else None
        if status in (403, 429):
            stopped.set()
        return dict(symbol=symbol, dates=[start, end], end=datetime.now(timezone.utc).isoformat(), error=getattr(exc, "code", type(exc).__name__), status=status)


def run_round(index, jobs, outdir, *, exact=False):
    path = outdir / f"warmup-{index}.jsonl.gz"
    done = set()
    if path.exists():
        with gzip.open(path, "rt") as f:
            for line in f:
                row = json.loads(line)
                done.add((row["symbol"], *row.get("dates", DAYS)))
    todo = [job for job in jobs if job not in done]
    if todo:
        with ThreadPoolExecutor(max_workers=24) as workers, gzip.open(path, "at", compresslevel=1) as out:
            for row in workers.map(partial(capture, exact=exact), todo):
                if row is not None:
                    out.write(json.dumps(row, separators=(",", ":")) + "\n")
    if stopped.is_set():
        raise SystemExit("腾讯返回 403 或 429，已保留本轮观察")


DAYS = ("2026-12-03", "2026-12-04")
stopped = threading.Event()


def outstanding(output, symbols, before):
    slots = [datetime.fromisoformat(day + "T" + hm + ":00+08:00") + timedelta(minutes=i*5)
             for day, hm, n in [(DAYS[0], "14:05", 12), (DAYS[1], "09:35", 10)] for i in range(n)]
    previous, ready, ready_values, errors = {}, set(), {}, {}
    for file in sorted(output.glob("warmup-*.jsonl.gz")):
        if int(file.stem.split("-")[-1].split(".")[0]) >= before:
            continue
        with gzip.open(file, "rt") as raw:
            for line in raw:
                row = json.loads(line)
                symbol = row["symbol"]
                start, end = row.get("dates", DAYS)
                key = symbol, start, end
                errors[key] = (*errors.get(key, ())[-1:], row.get("error"))
                for slot in slots:
                    if not start <= slot.date().isoformat() <= end:
                        continue
                    k = symbol, slot
                    price = row.get("bars", {}).get(slot.isoformat())
                    eligible = price is not None and row["last"] > slot.isoformat()
                    if price is not None and k in ready and ready_values[k] != price:
                        ready.remove(k)
                    if eligible and previous.get(k) == price:
                        ready.add(k)
                        ready_values[k] = price
                    previous[k] = price if eligible else None
    jobs = []
    for s in symbols:
        missing = {t.date().isoformat() for t in slots if (s, t) not in ready}
        if not missing:
            continue
        # 跨日请求反复未通过适配时，按日读取仍能保留另一日的有效部分。
        if errors.get((s, *DAYS)) == ("invalid_response", "invalid_response"):
            jobs.extend((s, day, day) for day in sorted(missing)
                        if errors.get((s, day, day)) != ("invalid_response", "invalid_response"))
        else:
            jobs.append((s, *DAYS))
    return jobs


if __name__ == "__main__":
    catalog, output = map(Path, sys.argv[1:])
    codes = json.loads(catalog.read_text())["codes"]
    symbols = sorted(s for s in codes if s.endswith((".SH", ".SZ")))
    assert len(set(symbols)) == len(symbols) == 5225
    output.mkdir(parents=True, exist_ok=True)
    for index in (1, 2, 3, 4, 5):
        jobs = [(s, *DAYS) for s in symbols] if index <= 2 else outstanding(output, symbols, index)
        if not jobs:
            break
        run_round(index, jobs, output)
        print(f"第 {index} 轮处理 {len(jobs)} 项证券窗口", flush=True)
    # 分日已证实缺失的证券保留原状态，对仍有价格但未凑齐的名单按确切窗口再取两份。
    left = sorted({s for s, _, _ in outstanding(output, symbols, 6)})
    # 同一日连续两次被整日校验拒绝的标的也须核实坏行是否处在指标窗口。
    for file in (output / "warmup-3.jsonl.gz", output / "warmup-4.jsonl.gz"):
        if file.exists():
            with gzip.open(file, "rt") as raw:
                left = sorted(set(left) | {r["symbol"] for r in map(json.loads, raw) if r.get("error") == "invalid_response"})
    for index in (6, 7):
        run_round(index, [(s, *DAYS) for s in left], output, exact=True)
        print(f"第 {index} 轮复核 {len(left)} 个精确窗口", flush=True)
