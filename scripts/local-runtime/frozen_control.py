"""隔离验收对同一 SQLite 快照和原凭据上下文的只读访问。"""

from contextlib import closing
import os
from pathlib import Path
import sqlite3

from dotenv import dotenv_values

from src.services.thesis_ledger_control import ThesisLedgerControlStore


class FrozenControl(ThesisLedgerControlStore):
    def __init__(self, path):
        self.database_path = str(path.resolve(strict=True))

    def _connect(self):
        db = sqlite3.connect(Path(self.database_path).as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return closing(db)


def load_key_environment(path):
    values = dotenv_values(path, interpolate=False)
    for name in ("THESIS_LEDGER_DSA_SECRET_KEY", "THESIS_LEDGER_DSA_SECRET_KEY_VERSION",
                 "THESIS_LEDGER_DSA_SECRET_KEY_PREVIOUS", "THESIS_LEDGER_DSA_SECRET_KEY_PREVIOUS_VERSION",
                 "TUSHARE_HTTP_URL"):
        if values.get(name):
            os.environ[name] = values[name]
