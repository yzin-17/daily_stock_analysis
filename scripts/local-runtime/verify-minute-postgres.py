"""在 infra 的隔离专库中复读 D1 原回执与后续同值观察。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import psycopg
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.data.minute_postgres import MinuteSeries, connect, read_window, write_window  # noqa: E402


FIRST_SHA = "f98574f24c9a48abd481f124368c4de053583f7e0f095f19cb22dc1235f2d4bb"
LATER_SHA = "ade7a9881f6c1fba7bbc1ac6228e17dda42e253fc04259e3695b01395162222e"
DAY = date(2026, 11, 30)
FIRST = datetime.fromisoformat("2026-11-30T18:49:58.721354+08:00")
LATER = datetime.fromisoformat("2026-11-30T18:50:15.642483+08:00")
START = datetime.fromisoformat("2026-11-30T09:30:00+08:00")
END = datetime.fromisoformat("2026-11-30T16:00:00+08:00")
EXCHANGE = "XHKG"


def counts(series):
    with connect() as db:
        return tuple(db.execute(query, (Jsonb(asdict(series)),)).fetchone()["n"] for query in (
            "SELECT count(*) AS n FROM minute_bar_facts WHERE series = %s",
            "SELECT count(*) AS n FROM minute_bar_observations WHERE series = %s",
        ))


def write(first, later, series):
    write_window(first, exchange=EXCHANGE)
    assert counts(series) == (66, 66)
    write_window(first, exchange=EXCHANGE)
    assert counts(series) == (66, 66)
    write_window(later, exchange=EXCHANGE)
    assert counts(series) == (66, 132)
    print(f"写进程 {os.getpid()}，首次 66/66，原回执重放 66/66，更晚回执 66/132（事实/观察）。")


def check_role():
    with connect() as db:
        role = db.execute("""
            SELECT current_database() AS db, current_user AS app, rolsuper, rolcreatedb, rolcreaterole,
                   rolreplication, rolbypassrls FROM pg_roles WHERE rolname = current_user
        """).fetchone()
        assert role["db"] == "dsa_fixture" and role["app"] == "dsa_fixture_app"
        assert not any(role[k] for k in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls"))
        assert db.execute("SELECT version FROM dsa_schema_migrations ORDER BY version").fetchall() == [
            {"version": version} for version in range(1, 10)]
        assert db.execute("""
            SELECT bool_and(tableowner = current_user) AS owned FROM pg_tables
            WHERE schemaname = 'public' AND tablename IN ('minute_bar_facts', 'minute_bar_observations')
        """).fetchone()["owned"]
        params = db.info.get_parameters()
    params.update(dbname=os.environ["DSA_ISOLATED_MAIN_DB"], password=os.environ["DSA_POSTGRES_PASSWORD"])
    with psycopg.connect(**params, autocommit=True) as main:
        for statement in ("INSERT INTO existing_main_data VALUES (43)", "CREATE TABLE forbidden_dsa_probe (v integer)"):
            try:
                main.execute(statement)
            except psycopg.errors.InsufficientPrivilege:
                continue
            raise AssertionError("DSA 角色可在主库写入")


def verify_original(first, series):
    expected = first["bars"]
    assert counts(series) == (66, 132)
    assert read_window(series, START, END, as_of=END) == []
    assert read_window(series, START, END, as_of=FIRST - timedelta(microseconds=1)) == []
    rows = read_window(series, START, END, as_of=FIRST)
    assert rows == read_window(series, START, END, as_of=LATER)
    assert len(expected) == len(rows) == 66
    assert {row["series"]["provider_id"] for row in rows} == {"futu"}
    assert series == MinuteSeries("HK", EXCHANGE, "00700.HK", "STOCK", "5m", "none", "provider-native", "futu", "futu", "regular")
    for row, point in zip(rows, expected, strict=True):
        assert row["series"] == asdict(series)
        assert row["trading_date"] == DAY and row["completion_status"] == point["completionStatus"]
        assert row["closed_at"] == datetime.fromisoformat(point["timestamp"])
        assert row["source_label"] == point["timestamp"] and row["timestamp_convention"] == "interval-end"
        assert row["available_at"] == FIRST and row["input_fingerprint"] == first["inputFingerprint"]
        assert row["source_price_basis"] == first["sourcePriceBasis"] and row["provenance"] == first["provenance"]
        for field in ("open", "high", "low", "close", "volume", "amount"):
            assert row[field] == point[field]
    closes = [row["close"] for row in rows]
    ema = sum(closes[:20]) / 20
    assert ema == Decimal("354.15")
    for price in closes[20:]:
        ema += (price - ema) * 2 / 21
    assert rows[-1]["closed_at"] == END and closes[-1] == Decimal("359.2")
    assert ema.quantize(Decimal("0.000000001")) == Decimal("358.792843192")
    print(f"读进程 {os.getpid()}，市场收盘/首次可见前 1 微秒/恰好可见/后次观察 = 0/0/66/66。")
    print(f"00700.HK XHKG futu/futu 5m none；末根 {END.isoformat()}，收盘 {closes[-1]}，EMA20 {ema:.9f}。")
    print(f"首次可见 {FIRST.isoformat()}，已核对逐根量价、来源口径、输入指纹及权限。")


def verify_corrections(first):
    template = deepcopy(first)
    template["bars"] = [template["bars"][-1]]
    template["provenance"] = {**template["provenance"], "upstreamSource": "controlled-p1"}
    series = MinuteSeries.from_response(template, exchange=EXCHANGE)

    def observe(seconds, price):
        window = deepcopy(template)
        stamp = (FIRST + timedelta(seconds=seconds)).isoformat()
        digest = sha256(f"controlled-{seconds}-{price}".encode()).hexdigest()
        window["inputFingerprint"] = digest
        window["sourcePriceBasis"].update(observedAt=stamp, revision={"origin": "local-observation", "contentHash": digest})
        window["bars"][0].update(availableAt=stamp, close=Decimal(price))
        return window

    a, b, again = observe(0, "359.2"), observe(1, "359.1"), observe(2, "359.2")
    write_window(a, exchange=EXCHANGE)
    write_window(again, exchange=EXCHANGE)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda window: write_window(window, exchange=EXCHANGE), (b, b)))
    for seconds, price in enumerate(("359.2", "359.1", "359.2")):
        stamp = FIRST + timedelta(seconds=seconds)
        row, = read_window(series, START, END, as_of=stamp)
        assert row["available_at"] == stamp and row["close"] == Decimal(price)
    conflict = observe(1, "359.0")
    extra = {**conflict["bars"][0], "timestamp": "2026-11-30T15:55:00+08:00"}
    conflict["bars"].insert(0, extra)
    try:
        write_window(conflict, exchange=EXCHANGE)
    except ValueError as exc:
        assert "冲突" in str(exc)
    else:
        raise AssertionError("未识别同一时刻的冲突")
    assert counts(series) == (2, 3)
    print("受控来源 A→B→A 乱序回填及并发重放已复读，同刻冲突整窗回滚。")

    correction = observe(3, "359.0")
    basis_at = FIRST + timedelta(seconds=5)
    correction["sourcePriceBasis"]["observedAt"] = basis_at.isoformat()
    write_window(correction, exchange=EXCHANGE)
    before, = read_window(series, START, END, as_of=basis_at - timedelta(microseconds=1))
    after, = read_window(series, START, END, as_of=basis_at)
    assert before["close"] == Decimal("359.2") and after["close"] == Decimal("359.0")
    assert after["available_at"] == FIRST + timedelta(seconds=3)
    assert datetime.fromisoformat(after["source_price_basis"]["observedAt"]) == basis_at
    print("受控更正的价格口径后到两秒，口径可见前一微秒仍读 359.2，恰在可见时读 359.0。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["write", "read"])
    parser.add_argument("receipts", type=Path)
    args = parser.parse_args()
    if (not __debug__ or os.getenv("DSA_ISOLATED_MAIN_DB") != "ledger_fixture"
            or os.getenv("DSA_POSTGRES_DB") != "dsa_fixture" or os.getenv("DSA_POSTGRES_HOST") != "127.0.0.1"):
        parser.error("请通过 infra 隔离专库入口以正常 Python 模式运行")
    raw = (args.receipts / "2026-11-30-c52f84a5-ea27-4577-95c8-48a784339ebe.json").read_bytes()
    assert sha256(raw).hexdigest() == FIRST_SHA
    first = json.loads(raw, parse_float=Decimal)["response"]
    other = args.receipts / "2026-11-30-b51816f1-6808-4c51-ae38-e4fd7e6d7e1f.json"
    later_raw = other.read_bytes()
    assert sha256(later_raw).hexdigest() == LATER_SHA
    later = json.loads(later_raw, parse_float=Decimal)["response"]
    assert {datetime.fromisoformat(p["availableAt"]) for p in first["bars"]} == {FIRST}
    assert {datetime.fromisoformat(p["availableAt"]) for p in later["bars"]} == {LATER}
    series = MinuteSeries.from_response(first, exchange=EXCHANGE)
    if args.phase == "write":
        write(first, later, series)
    else:
        check_role()
        verify_original(first, series)
        verify_corrections(first)


if __name__ == "__main__":
    main()
