"""在部署锁内且全部 SQLite 写入进程已停止时，执行双库迁移或恢复。"""
import argparse
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import sys
import tarfile
from uuid import uuid4

import sqlite_cutover_delta as delta
from src.data.minute_postgres import connect
from src.data.storage_backend import activation, postgres_active

freeze = import_module("freeze-dsa-sqlite")


def write_json(path, content):
    pending = path.with_suffix(".pending")
    with pending.open("w") as out:
        json.dump(content, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    pending.replace(path)


def apply(data, marker):
    if marker.exists():
        raise ValueError("该数据卷已经切换")
    work = data / "storage-migrations" / uuid4().hex
    base = work / "base"
    base.mkdir(parents=True, mode=0o700)
    archive = work / "freeze.tar"
    with archive.open("xb") as out:
        freeze.bundle(data, out)
    with tarfile.open(archive) as src:
        for name in (*freeze.NAMES, "snapshot.json"):
            with (base / name).open("xb") as out:
                out.write(src.extractfile(name).read())
    delta.source_files(base)
    archive.unlink()
    print("停写备份", work, (base / "snapshot.json").read_text(), flush=True)
    with connect() as db:
        for name, groups in delta.GROUPS.items():
            for batch in groups:
                delta.migration.migrate(base / name, batch=batch, target_db=db)
    tables = delta.preserve(base, work / "baseline.json")["tables"]
    if any(v["before"] != v["after"] or v["deletes"] or v["writes"] for v in tables.values()):
        raise ValueError("停写点逐表校验失败")
    receipt = {t: {k: v[k] for k in ("source", "beforeRows", "afterRows", "before", "after")} for t, v in tables.items()}
    write_json(work / "tables.json", receipt)
    write_json(marker, dict(database=os.environ["DSA_POSTGRES_DB"], migration=work.name))
    print("已切换", len(receipt), "项逐表校验", flush=True)


def rollback(data, marker):
    if not postgres_active():
        print("尚未启用 PostgreSQL，SQLite 仍保有停写点数据")
        return
    work = data / "storage-migrations" / json.loads(marker.read_text())["migration"]
    base = work / "base"
    recovery = work / ("rollback-" + uuid4().hex)
    recovery.mkdir(mode=0o700)
    journal = recovery / "delta.json"
    delta.preserve(base, journal)
    checksum = sha256(journal.read_bytes()).hexdigest()
    restored = recovery / "restored"
    delta.restore(base, journal, restored, checksum)
    for name in freeze.NAMES:
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = data / (name + suffix)
            if sidecar.exists():
                sidecar.rename(recovery / sidecar.name)
        (restored / name).replace(data / name)
    marker.rename(recovery / marker.name)
    print("回退已恢复两库，增量包", journal, checksum, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("apply", "rollback"))
    args = parser.parse_args()
    os.umask(0o077)
    marker = activation()
    try:
        {"apply": apply, "rollback": rollback}[args.operation](marker.parent, marker)
    except Exception as error:
        # SQL 约束错误可能含密文或正文。只显示无原始数据的本地校验诊断。
        sys.exit(str(error) if type(error) is ValueError else f"存储操作失败（{type(error).__name__}）")
