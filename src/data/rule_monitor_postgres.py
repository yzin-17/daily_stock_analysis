"""使用 DSA 专库保存监测运行，沿用同一套调度、领取和结算规则。"""

from contextlib import contextmanager
import time

from src.data.minute_postgres import connect
from src.data.postgres_statements import PostgresStatements
from src.services.rule_monitor_store import RuleMonitorStore


class PostgresRuleMonitorStore(RuleMonitorStore):
    def __init__(self, *, clock=time.time):
        self.clock = clock
        with self.connection(True) as db:
            db.execute("INSERT INTO config VALUES(1,0,0,'[]') ON CONFLICT(id) DO NOTHING")

    @staticmethod
    def encode_snapshot_body(body):
        # 历史正文可能含 U+0000，PostgreSQL 以 bytea 保存完整的 UTF-8。
        return body.encode("utf-8") if body is not None else None

    @contextmanager
    def connection(self, write=False):
        with connect() as db:
            if not write:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            db.execute("SET LOCAL search_path TO rule_monitor")
            if write:
                # 同一监测器只有一个调度和一个活动轮次。锁覆盖读到期、入队、推进及领取。
                db.execute("LOCK TABLE config IN SHARE ROW EXCLUSIVE MODE")
            yield PostgresStatements(db)
