"""沪深行业资讯的明确归属和单来源覆盖。"""

from datetime import timedelta
from functools import partial
import re
import time
from typing import Literal

from pydantic import Field, model_validator

from .thesis_ledger_news_contract_v1 import NewsModel, NewsRequest
from .thesis_ledger_news_feed_contract_v1 import NewsFeedRequest
from .thesis_ledger_news_gateway import execute_news_request
from .thesis_ledger_news_identity import news_time, news_url


_SOURCES = {
    "hithink": ("hithink", "hithink-news-stock-timeline"),
    "cls": ("cls", "cls-roll"),
}
_PAGE_SIZE = 10
_MAX_PAGES = 6


class IndustryNewsRequest(NewsModel):
    contractVersion: Literal[1] = 1
    requestId: str = Field(min_length=1, max_length=128)
    industryCode: str = Field(pattern=r"^[A-Z][0-9]{2}$")
    providerId: Literal["hithink", "cls"]
    symbol: str | None = Field(default=None, pattern=r"^[0-9]{6}\.(SH|SZ)$")
    publishedStart: str
    publishedEnd: str
    requestBudgetMs: int = Field(default=18_000, ge=1, le=30_000)

    @model_validator(mode="after")
    def validate_scope(self):
        if (self.providerId == "hithink") != (self.symbol is not None):
            raise ValueError("同花顺需要一只沪深股票，财联社快讯按市场读取")
        window = news_time(self.publishedEnd) - news_time(self.publishedStart)
        if not timedelta() < window <= timedelta(days=2):
            raise ValueError("新闻发布时间窗口需大于 0 且不超过 48 小时")
        return self


def industry_members(snapshot, code):
    labels = {}
    for row in snapshot["items"]:
        label = row["industry"]
        if label is not None and re.match(rf"^{code}(?![0-9])", label):
            labels.setdefault(label, set()).add(row["symbol"])
    if len(labels) != 1:
        return None, set()
    return next(iter(labels.items()))


def _news_request(query):
    scope = {key: getattr(query, key) for key in ("requestId", "publishedStart", "publishedEnd", "requestBudgetMs")}
    if query.symbol is None:
        return NewsFeedRequest(market="CN", limit=_PAGE_SIZE, **scope)
    return NewsRequest(instrument={"symbol": query.symbol, "market": "CN", "assetType": "STOCK"},
                       limit=_PAGE_SIZE, **scope)


def _read_pages(read, query, target):
    request = _news_request(query)
    deadline = time.monotonic() + request.requestBudgetMs / 1000
    pages, cursors, reasons = [], set(), set()
    responses = attempts = 0
    for _ in range(_MAX_PAGES):
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining <= 0 and pages:
            reasons.add("news_pagination_budget_exhausted")
            break
        page = read(request.model_copy(update={"requestBudgetMs": max(1, remaining)}), target=target)
        responses += 1
        attempts += page.upstreamAttempts
        if page.status != "unavailable" and pages and page.route != pages[0].route:
            reasons.add("news_source_changed_during_pagination")
            break
        pages.append(page)
        cursor = page.nextCursor
        if cursor is None:
            break
        if cursor in cursors:
            reasons.add("news_pagination_did_not_advance")
            break
        cursors.add(cursor)
        request = request.model_copy(update={"cursor": cursor})
    else:
        reasons.add("news_pagination_page_limit")
    return pages, reasons, responses, attempts


def read_industry_news(runtime, query, snapshot, label, members):
    target = _SOURCES[query.providerId]
    pages, reasons, responses, attempts = _read_pages(partial(execute_news_request, runtime), query, target)
    successful = [page for page in pages if page.status != "unavailable"]
    by_id = {}
    for page in pages:
        reasons.update(set(page.coverage.missingReasons) - {"pagination_truncated"})
        for item in page.items:
            previous = by_id.setdefault(item.id, item)
            if (news_url(previous.url), previous.publishedAt, previous.contentFingerprint) != (
                    news_url(item.url), item.publishedAt, item.contentFingerprint):
                reasons.add("conflicting_source_records")
    errors = [error.model_dump() for page in pages for error in page.errors]
    last = pages[-1]
    truncated = last.coverage.truncated or (len(pages) > 1 and last.status == "unavailable")
    if truncated:
        reasons.add("pagination_truncated")
    complete = last.coverage.complete and not (errors or reasons)

    items = []
    unattributed = 0
    for item in by_id.values():
        related = {instrument.symbol for instrument in item.relatedInstruments
                   if instrument.market == "CN" and instrument.assetType == "STOCK"}
        if not related:
            unattributed += 1
        if matched := sorted(related & members):
            attribution = {"basis": "security_timeline", "memberSymbols": matched}
            items.append({**item.model_dump(), "attribution": attribution})

    covered_members = [query.symbol] if query.symbol and complete else []
    industry_complete = len(covered_members) == len(members) and not unattributed
    gaps = set(reasons)
    if errors:
        gaps.add("news_source_unavailable")
    if len(covered_members) != len(members):
        gaps.add("industry_members_not_covered")
    if unattributed:
        gaps.add("source_attribution_unavailable")
    return {
        "contractVersion": 1,
        "requestId": query.requestId,
        "status": "unavailable" if not successful else "available" if industry_complete else "partial",
        "industry": {"code": query.industryCode, "label": label, "classification": snapshot["classification"],
                     "updatedOn": snapshot["updatedOn"], "source": snapshot["source"]},
        "source": {"providerId": target[0], "upstreamSource": target[1],
                   "route": pages[0].route.model_dump() if pages[0].route else None,
                   "fetchedAt": last.fetchedAt, "responses": responses, "upstreamAttempts": attempts},
        "coverage": {
            "complete": industry_complete,
            "totalMembers": len(members),
            "requestedMember": query.symbol,
            "membersWithCompleteWindow": covered_members,
            "window": {"publishedStart": query.publishedStart, "publishedEnd": query.publishedEnd,
                       "complete": complete, "truncated": truncated},
            "observedCount": len(by_id),
            "unattributedCount": unattributed,
            "missingReasons": sorted(gaps),
        },
        "items": items,
        "errors": errors,
    }
