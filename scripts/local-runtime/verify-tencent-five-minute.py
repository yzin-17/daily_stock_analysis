"""在隔离 PostgreSQL 回放沪深腾讯盘中回执，复核确认时点和热启动 EMA20。"""

import argparse
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import os
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.tencent_minute_postgres import read_as_of, read_close_as_of, record_observation
from src.services.thesis_ledger_minute_contract_v1 import MinutePoint

SYMBOLS = ("600036.SH", "002371.SZ")
SH = ZoneInfo("Asia/Shanghai")
CLAIMS = {
    "600036.SH": ("09:40:05.499871", Decimal("42.00")),
    "002371.SZ": ("09:45:05.488746", Decimal("551.60")),
}


def receipts(root, symbol):
    for phase in ("first", "second", "confirm"):
        path = root / "20261202-cn-sources" / f"{phase}-tencent-{symbol}.json"
        sample = json.loads(path.read_text())
        assert (sample["source"], sample["symbol"], sample["convention"]) == ("tencent", symbol, "source-native")
        assert len(sample["attempts"]) == 1 and sample["attempts"][0]["status"] == 200
        labels = {datetime.fromisoformat(sample["date"] + "T" + label).replace(tzinfo=SH): None
                  for label in sample["requestedLabels"]}
        for point in sample["selected"]:
            t = datetime.fromisoformat(point["timestamp"])
            assert t in labels
            labels[t] = MinutePoint.model_validate(point)
        assert datetime.fromisoformat(sample["observedAt"]) <= datetime.fromisoformat(sample["finished"])
        yield datetime.fromisoformat(sample["finished"]), datetime.fromisoformat(sample["lastLabel"]), labels


def write(root):
    for symbol in SYMBOLS:
        inputs = list(receipts(root, symbol))
        for observed, last, points in inputs:
            assert record_observation(symbol, observed, last, points) == len(points)
            assert record_observation(symbol, observed, last, points) == 0


def previous_emas(root):
    # 独立预热输入只用于验证计算，没有写入腾讯行情表。上个交易日最末的五分钟收线衔接开盘。
    path = root / "20261202-server-reuse/pg-repeat2.jsonl"
    assert sha256(path.read_bytes()).hexdigest() == "1e7f1008328008c1f4bc84efdffba54633c3493be2ebeb67c55acc14b3a793e3"
    prices = defaultdict(list)
    for line in path.read_text().splitlines():
        row = json.loads(line)
        assert datetime.fromisoformat(row["visible"]).astimezone(SH).date().isoformat() == "2026-12-02"
        prices[row["symbol"]].append((datetime.fromisoformat(row["closedAt"]), Decimal(row["close"])))
    result = {}
    for symbol in SYMBOLS:
        points = sorted(prices[symbol])
        assert len(points) == 21 and points[-1][0].astimezone(SH).strftime("%H:%M") == "15:00"
        assert all(b[0] - a[0] == timedelta(minutes=5) for a, b in zip(points, points[1:]))
        seed = sum(v for _, v in points[:20]) / 20
        result[symbol] = seed + (points[-1][1] - seed) * 2 / 21
    return result


def read(root):
    previous = previous_emas(root)
    for symbol in SYMBOLS:
        closed = datetime.fromisoformat("2026-12-03T09:35:00+08:00")
        clock, price = CLAIMS[symbol]
        confirmed = datetime.fromisoformat("2026-12-03T" + clock).replace(tzinfo=SH)
        inputs = list(receipts(root, symbol))
        first = inputs[0][0]
        unseen = read_close_as_of(symbol, closed, as_of=first - timedelta(microseconds=1))
        assert unseen["status"] == "pending" and unseen["first_seen_at"] is None and unseen["ohlc"] is None
        for t in (first, confirmed - timedelta(microseconds=1)):
            row, = read_as_of(symbol, closed, closed, as_of=t)
            assert row["status"] == "pending" and row["first_seen_at"] == first
            assert row["confirmed_at"] is None and row["ohlc"] is None
        for t in (confirmed, inputs[-1][0]):
            row, = read_as_of(symbol, closed, closed, as_of=t)
            assert row["status"] == "confirmed" and row["closed_at"] == closed
            assert row["first_seen_at"] == first and row["confirmed_at"] == confirmed and row["ohlc"][3] == price
        next_close = closed + timedelta(minutes=5)
        next_row, = read_as_of(symbol, next_close, next_close, as_of=inputs[-1][0])
        assert next_row["status"] == "pending" and next_row["ohlc"] is None
        ema = previous[symbol] + (row["ohlc"][3] - previous[symbol]) * 2 / 21
        expected = {"600036.SH": "42.026970522", "002371.SZ": "565.079293651"}
        assert ema.quantize(Decimal("0.000000001")) == Decimal(expected[symbol])
        print(json.dumps(dict(symbol=symbol, closedAt=closed.isoformat(), firstSeenAt=first.astimezone(SH).isoformat(),
                              confirmedAt=confirmed.isoformat(), delaySeconds=(confirmed-closed).total_seconds(),
                              firstToConfirmedSeconds=(confirmed-first).total_seconds(), close=str(price),
                              previousFutuEMA20=str(previous[symbol]), warmStartedEMA20=str(ema),
                              nextCloseStatus=next_row["status"]), ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("write", "read"))
    parser.add_argument("receipts", type=Path)
    args = parser.parse_args()
    if os.environ.get("DSA_POSTGRES_DB") != "dsa_fixture":
        parser.error("回放使用 infra 隔离专库")
    (write if args.phase == "write" else read)(args.receipts)
