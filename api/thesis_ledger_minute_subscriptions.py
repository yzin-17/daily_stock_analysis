"""由筛选 Worker 更新订阅需求，DSA 在自己的生命周期内采集。"""

import asyncio
import logging
import os
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from api.thesis_ledger_auth import require_control_token
from api.thesis_ledger_minute_collection import MinuteSubscriptionCollector
from api.thesis_ledger_tencent_screening import TencentTrackingCollector

router = APIRouter(prefix="/thesis-ledger/control", dependencies=[Depends(require_control_token)])
logger = logging.getLogger(__name__)



class SubscriptionDemand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    symbols: list[Annotated[str, StringConstraints(pattern=r"^(?:[0-9]{5}\.HK|[0-9]{6}\.(?:SH|SZ))$")]]


class ScreeningMinuteSubscriptions:
    def __init__(self, collector=None, *, tencent=None):
        self.tencent = tencent or TencentTrackingCollector()
        self.collector = collector or MinuteSubscriptionCollector()
        self.wanted = frozenset()
        self.wake = asyncio.Event()
        self.task = None
        self.stopping = False
        self.state = {"active": [], "error": None, **dict(self.collector.counts)}

    def replace(self, symbols):
        desired = frozenset(symbols)
        if desired != self.wanted:
            self.wanted = desired
            self.wake.set()
            if self.task is None:
                self.task = asyncio.create_task(self.run())
        return self.status()

    def status(self):
        return {"requested": sorted(self.wanted), **self.state}

    async def run(self):
        try:
            while not self.stopping:
                self.wake.clear()
                wanted = self.wanted
                error = None
                try:
                    active = await asyncio.to_thread(self.collector.reconcile, wanted, lambda s: s in self.wanted)
                    if wanted - active:
                        error = "subscription_quota_exhausted"
                    elif self.collector.feed and self.collector.feed.release_pending:
                        error = "subscription_release_pending"
                except Exception as exc:
                    error = getattr(exc, "code", None) or "subscription_unavailable"
                    active = self.collector.feed.active & wanted if self.collector.feed else set()
                    if error != self.state["error"]:
                        logger.warning("五分钟订阅待重试 code=%s type=%s", error, type(exc).__name__)
                self.state = {"active": sorted(active), "error": error, **dict(self.collector.counts)}
                if not self.wanted and not self.collector.feed:
                    return
                if not self.stopping:
                    try:
                        await asyncio.wait_for(self.wake.wait(), timeout=15)
                    except TimeoutError:
                        pass
        finally:
            self.task = None

    async def stop(self):
        self.stopping = True
        self.wanted = frozenset()
        self.wake.set()
        if self.task:
            await self.task
        await asyncio.to_thread(self.collector.close)


@router.put("/minute-subscriptions")
async def replace_minute_subscriptions(body: SubscriptionDemand, request: Request):
    service = request.app.state.screening_minute_subscriptions
    if not os.environ.get("DSA_POSTGRES_PASSWORD"):
        return {**service.replace([]), "enabled": False}
    hk = [s for s in body.symbols if s.endswith(".HK")]
    status = service.replace(hk)
    await asyncio.to_thread(service.tencent.poll, set(body.symbols) - set(hk))
    return {**status, "enabled": True}


@router.get("/minute-subscriptions")
async def minute_subscription_status(request: Request):
    return {**request.app.state.screening_minute_subscriptions.status(), "enabled": bool(os.getenv("DSA_POSTGRES_PASSWORD"))}
