"""明确开关的收费资料监测工作线程；任务和版本均以SQLite为准。"""

import asyncio
import logging
from pathlib import Path
import threading
import time
import uuid

from src.services.rule_monitor_fetch import DocumentError, fetch_document
from src.services.rule_monitor_observations import RuleMonitorObservations
from src.services.rule_monitor_registry import sources
from src.services.rule_monitor_store import RuleMonitorStore

logger = logging.getLogger(__name__)
VERSION = "rule-source-monitor-v1"


class RuleMonitorRuntime:
    def __init__(self, store, *, registry=sources, fetch=None):
        self.store = store
        self.observations = RuleMonitorObservations(self.store)
        self.registry, self.fetch = registry, fetch or fetch_document
        self.halt, self.wake = threading.Event(), threading.Event()
        self.thread = None

    def status(self):
        return {"version": VERSION, "config": self.store.config(),
            "sources": [source.public() for source in self.registry().values()],
            "latestRun": self.store.job(), "observations": self.observations.status()}

    def validate_sources(self, identities, *, allow_empty=False):
        if (not identities and not allow_empty) or len(set(identities)) != len(identities):
            raise ValueError("监测来源范围无效")
        registry = self.registry()
        if any(identity not in registry for identity in identities):
            raise ValueError("监测来源未登记")

    def enqueue(self, identity, identities):
        self.validate_sources(identities)
        result = self.store.enqueue(identity, identities)
        self.wake.set()
        return result

    async def _execute(self, job, owner, budget_seconds=300, *, capture=False):
        deadline = time.monotonic() + max(0, min(300, budget_seconds))
        registry = self.registry()
        selected = [registry[identity] for identity in job["sourceIds"]]
        documents = {document["url"]: document["title"] for source in selected for document in source.documents}
        for source in selected:
            if not self.observations.record(job["id"], owner, kind="pack", identity=source.identity,
                    name=source.name, digest=source.digest, raw_digest=source.digest, dataset=source.dataset,
                    snapshot=source.snapshot):
                return
        captured = {}
        for url, title in documents.items():
            if self.halt.is_set():
                self.store.finish(job["id"], owner, "monitor_stopped", interrupted=True)
                return
            remaining = deadline - time.monotonic()
            result = None
            error = "run_budget_exceeded"
            if remaining > 0:
                try:
                    async with asyncio.timeout(remaining):
                        result = await self.fetch(url, budget_seconds=remaining)
                    error = None
                except DocumentError as failure:
                    error = failure.code
                except TimeoutError:
                    error = "run_budget_exceeded"
            if not self.observations.record(job["id"], owner, kind="document", identity=url, name=title,
                    digest=result["contentHash"] if result else None,
                    raw_digest=result["rawHash"] if result else None, error=error,
                    snapshot=result.get("snapshot") if result else None):
                return
            if capture:
                captured[url] = result
            result = None
        return captured if self.store.finish(job["id"], owner) else None

    def inspect_once(self, identity, *, budget_seconds=10):
        self.validate_sources([identity])
        owner, job_id = str(uuid.uuid4()), str(uuid.uuid4())
        job = self.store.start_inline(job_id, owner, [identity])
        if job is None:
            raise ValueError('monitor_busy')
        try:
            captured = asyncio.run(self._execute(job, owner, budget_seconds, capture=True))
            if self.store.job(job_id)['status'] != 'succeeded' or captured is None:
                raise ValueError('rule_refresh_incomplete')
            return job_id, captured
        except BaseException:
            self.store.finish(job_id, owner, 'rule_refresh_failed')
            raise

    def run_pending_once(self):
        owner = str(uuid.uuid4())
        job = self.store.claim(owner)
        if job is None:
            return False
        try:
            asyncio.run(self._execute(job, owner))
        except Exception:
            self.store.finish(job["id"], owner, "monitor_execution_failed")
            logger.warning("收费资料监测执行失败，任务=%s", job["id"])
        return True

    def _loop(self):
        while not self.halt.is_set():
            try:
                self.store.schedule_due(str(uuid.uuid4()))
                self.run_pending_once()
            except Exception:
                logger.warning("收费资料监测暂不可用，保留数据库状态")
            self.wake.wait(30)
            self.wake.clear()

    def start(self):
        if self.thread is not None:
            raise RuntimeError("监测运行时已启动")
        self.thread = threading.Thread(target=self._loop, name="rule-source-monitor", daemon=True)
        self.thread.start()

    def stop(self):
        self.halt.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join(30)
            if self.thread.is_alive():
                raise RuntimeError("监测运行时未在停止窗口内结束")


def create_rule_monitor_runtime(database_path):
    from src.data.storage_backend import postgres_active
    if postgres_active(database_path):
        from src.data.rule_monitor_postgres import PostgresRuleMonitorStore
        return RuleMonitorRuntime(PostgresRuleMonitorStore())
    path = Path(database_path).resolve().with_name("rule-source-monitor.sqlite")
    return RuleMonitorRuntime(RuleMonitorStore(path))
