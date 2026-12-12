"""只读冻结 DSA 两个 SQLite 库在同一时点的视图，将一致副本写入标准输出 tar 流。"""

import argparse
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import sys
import tarfile

NAMES = ("stock_analysis.db", "rule-source-monitor.sqlite")


def bundle(directory, output):
    with ExitStack() as stack:
        def reader(name):
            uri = (directory / name).resolve(strict=True).as_uri() + "?mode=ro"
            return stack.enter_context(closing(sqlite3.connect(uri, uri=True)))

        # 第二库读视图建立时，第一库必须与已固定的读视图一致。
        witness = reader(NAMES[0])
        version = witness.execute("PRAGMA data_version").fetchone()
        sources = [reader(name) for name in NAMES]
        for db in sources:
            db.execute("BEGIN")
            db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        pinned = datetime.now(timezone.utc).isoformat()
        if version != witness.execute("PRAGMA data_version").fetchone():
            raise ValueError("固定两个读视图期间第一库发生提交，请重新取样")
        with tarfile.open(fileobj=output, mode="w|") as archive:
            def add(name, data):
                entry = tarfile.TarInfo(name)
                entry.mode, entry.size = 0o600, len(data)
                archive.addfile(entry, BytesIO(data))

            hashes = {}
            for name, db in zip(NAMES, sources):
                with closing(sqlite3.connect(":memory:")) as copy:
                    db.backup(copy)
                    if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise ValueError("快照完整性检查失败")
                    data = copy.serialize()
                hashes[name] = sha256(data).hexdigest()
                add(name, data)
            add("snapshot.json", json.dumps({"pinnedAt": pinned, "sha256": hashes}).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    bundle(parser.parse_args().directory, sys.stdout.buffer)
