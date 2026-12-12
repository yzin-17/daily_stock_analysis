"""DSA 来源配置的 PostgreSQL 读取与页面授权事务。"""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import uuid
from secrets import token_bytes
import time

from psycopg import Error as PostgresError
from psycopg.errors import UniqueViolation
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from src.data.minute_postgres import connect
from src.data.postgres_statements import PostgresStatements
from src.services.provider_oauth_store import ProviderOAuthStore
from src.services.thesis_ledger_account_access_store import _identity, match_record, persisted_report
from src.services.thesis_ledger_capability_sources import CAPABILITY_SOURCES
from src.services.thesis_ledger_capability_verification import VerificationCatalog
from src.services.thesis_ledger_control import ThesisLedgerControlStore, _database_path, ControlCatalogStore, ControlContractError, ControlPolicyStore, _validate_provider_id, credential_snapshot_from_row


_route_catalog_connection = ContextVar("route_catalog_connection", default=None)


class ProviderPostgresStore:
    @contextmanager
    def route_catalog_scope(self):
        """一次目录读取共用物理连接，各次子查询仍在独立事务中执行。"""
        with connect() as db:
            token = _route_catalog_connection.set((self, db))
            try:
                yield
            finally:
                _route_catalog_connection.reset(token)

    @contextmanager
    def _provider_connection(self):
        scoped = _route_catalog_connection.get()
        if scoped is not None and scoped[0] is self and scoped[1].info.transaction_status == TransactionStatus.IDLE:
            db = scoped[1]
            with db.transaction():
                yield db
        else:
            with connect() as db:
                yield db

    def provider_credential_snapshot(self, provider_id):
        provider_id = _validate_provider_id(provider_id, "runtime-snapshot")
        with self._provider_connection() as db:
            row = db.execute("SELECT * FROM thesis_ledger_provider_config WHERE provider_id=%s",
                             (provider_id,)).fetchone()
        return credential_snapshot_from_row(provider_id, row)

    def account_report(self, provider_id, *, expected_snapshot=None):
        source = CAPABILITY_SOURCES.source(provider_id)
        with self._provider_connection() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            config = db.execute("SELECT * FROM thesis_ledger_provider_config WHERE provider_id=%s",
                                (provider_id,)).fetchone()
            snapshot = credential_snapshot_from_row(provider_id, config)
            if source.account_access_snapshot:
                snapshot = source.account_access_snapshot(snapshot)
            if expected_snapshot is not None and snapshot != expected_snapshot:
                return None
            settings = json.loads(config["settings_json"]) if config else {}
            level = source.account_access_level.parse(settings.get("accountLevel")) if source.account_access_level else None
            with db.cursor(row_factory=tuple_row) as cur:
                key = cur.execute("SELECT identity FROM thesis_ledger_account_access "
                                  "WHERE provider_id='@identity-key'").fetchone()
                row = cur.execute("SELECT identity,report_json FROM thesis_ledger_account_access "
                                  "WHERE provider_id=%s", (provider_id,)).fetchone()
        return match_record(snapshot, level, key, row)

    @staticmethod
    def write_account_report(db, snapshot, level, report):
        """由保存配置的事务调用，报告与刚写入的凭据版本一起提交。"""
        provider = snapshot.provider_id
        config = db.execute("SELECT * FROM thesis_ledger_provider_config WHERE provider_id=%s FOR UPDATE",
                            (provider,)).fetchone()
        current = credential_snapshot_from_row(provider, config)
        source = CAPABILITY_SOURCES.source(provider)
        if source.account_access_snapshot:
            current = source.account_access_snapshot(current)
        settings = json.loads(config["settings_json"]) if config else {}
        current_level = source.account_access_level.parse(settings.get("accountLevel")) if source.account_access_level else None
        if current != snapshot or current_level != level:
            raise ControlContractError("PROVIDER_CREDENTIAL_CHANGED", "账号配置变化，权限记录未采用")
        db.execute("INSERT INTO thesis_ledger_account_access VALUES ('@identity-key', %s, '{}') "
                   "ON CONFLICT (provider_id) DO NOTHING", (token_bytes(32),))
        key = db.execute("SELECT identity FROM thesis_ledger_account_access WHERE provider_id='@identity-key'").fetchone()
        persisted = persisted_report(snapshot, level, report)
        db.execute("INSERT INTO thesis_ledger_account_access (provider_id, identity, report_json) VALUES (%s, %s, %s) "
                   "ON CONFLICT (provider_id) DO UPDATE SET identity=excluded.identity, report_json=excluded.report_json",
                   (provider, _identity(snapshot, level, key["identity"]), json.dumps(persisted)))
        return persisted

    def verification_catalog(self):
        with self._provider_connection() as db, db.cursor(row_factory=tuple_row) as cur:
            records = cur.execute("SELECT route_id,context_id,evidence_json "
                                  "FROM thesis_ledger_capability_verification").fetchall()
        return VerificationCatalog(self, records=records)


class PostgresPolicyStore(ControlPolicyStore, ProviderPostgresStore):
    _revision_conflicts = (UniqueViolation,)

    @contextmanager
    def _connect(self):
        with self._provider_connection() as db:
            yield PostgresStatements(db)

    @staticmethod
    def _begin_policy_write(connection):
        # 首次应用尚无状态行；表锁也能串行化跨进程的首个修订。
        connection.execute("LOCK TABLE thesis_ledger_policy_state, thesis_ledger_route_admission_v3 "
                           "IN SHARE ROW EXCLUSIVE MODE")

    def policy_route_epoch(self, key, revision):
        from src.services.thesis_ledger_cache_route_epoch import epoch_from_history
        try:
            with connect() as db, db.cursor(row_factory=tuple_row) as cur:
                cur.execute("SELECT revision, enabled, routes_json FROM thesis_ledger_policy_history "
                            "WHERE consumer=%s AND status='applied' AND revision<=%s ORDER BY revision DESC",
                            ("thesis-ledger", revision))
                return epoch_from_history(iter(cur), key, revision)
        except (PostgresError, ValueError, TypeError):
            return revision


class PostgresCatalogStore(PostgresPolicyStore, ControlCatalogStore):
    def __init__(self):
        self._catalog_job_owner = f"pid:{os.getpid()}:{uuid.uuid4().hex}"

    @staticmethod
    def _begin_catalog_write(connection):
        connection.execute("LOCK TABLE thesis_ledger_catalog_generation, thesis_ledger_catalog_job, "
                           "thesis_ledger_catalog_ack IN SHARE ROW EXCLUSIVE MODE")

    def _catalog_worker(self):
        from src.services.thesis_ledger_catalog_worker import catalog_worker_for
        with connect() as db:
            key = f"postgres:{db.info.host}:{db.info.port}/{db.info.dbname}"
        return catalog_worker_for(key, lambda _: type(self)())


class PostgresControlStore(PostgresCatalogStore, ThesisLedgerControlStore):
    def __init__(self, database_path=None):
        super().__init__()
        self.database_path = database_path or _database_path()
        self._rotate_provider_credentials()

    def _catalog_worker(self):
        from src.services.thesis_ledger_catalog_worker import catalog_worker_for
        return catalog_worker_for(self.database_path, type(self))

    @staticmethod
    def _begin_provider_write(connection):
        connection.execute("LOCK TABLE thesis_ledger_provider_config IN SHARE ROW EXCLUSIVE MODE")


class PostgresProbeStore(PostgresCatalogStore):
    def __init__(self, database_path=None):
        self.database_path = database_path or _database_path()

    @contextmanager
    def _connect(self):
        with self._provider_connection() as db:
            db.execute("SET TRANSACTION READ ONLY")
            yield PostgresStatements(db)


class PostgresOAuthStore(ProviderOAuthStore):
    def __init__(self, *, encrypt, clock=time.time):
        self.encrypt = encrypt
        self.clock = clock

    @contextmanager
    def _transaction(self):
        with connect() as db:
            # 与 SQLite 的 BEGIN IMMEDIATE 对齐，保护会话和凭据的跨表条件提交。
            db.execute("LOCK TABLE thesis_ledger_provider_config, thesis_ledger_provider_oauth_session, "
                       "thesis_ledger_provider_tombstone IN SHARE ROW EXCLUSIVE MODE")
            yield PostgresStatements(db)
