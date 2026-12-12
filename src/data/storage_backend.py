"""运行态通过停写迁移发布的标记选择控制库。分钟专库独立配置。"""

import json
import os
from pathlib import Path


def activation(database_path=None):
    path = database_path or os.environ.get("DATABASE_PATH") or "./data/stock_analysis.db"
    return Path(path).resolve().with_name("dsa-storage-postgres.json")


def postgres_active(database_path=None):
    marker = activation(database_path)
    try:
        saved = json.loads(marker.read_text())
    except FileNotFoundError:
        return False
    if not saved.get("database") or saved["database"] != os.environ.get("DSA_POSTGRES_DB"):
        raise RuntimeError("已切换的数据卷与 PostgreSQL 目标不匹配")
    return True


def control_store(database_path=None):
    from src.services.thesis_ledger_control import ThesisLedgerControlStore
    return ThesisLedgerControlStore(database_path)


def oauth_store(database_path, **options):
    if postgres_active(database_path):
        from src.data.provider_postgres import PostgresOAuthStore
        return PostgresOAuthStore(**options)
    from src.services.provider_oauth_store import ProviderOAuthStore
    return ProviderOAuthStore(database_path, **options)
