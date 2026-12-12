from datetime import datetime
from zoneinfo import ZoneInfo

from api.thesis_ledger_market_discussion_sample import read_discussion_sample
from api import thesis_ledger_market_xueqiu_sample as xueqiu


def row(day, updated, url, forum):
    return f'''<li><cite class="date">{day}</cite><cite class="last">{updated}</cite>
        <a class="balink" href="{forum}">个股吧</a>
        <a class="note" href="{url}">原帖</a></li>'''


def test_discussion_uses_post_date_across_years_and_keeps_partial_pages():
    sh = row("12-31", "01-02 10:20", "/news,600036,778.html", "/list,600036.html")
    sz = row("2026-01-01", "01-02 10:10", "/news,002594,779.html", "/list,002594.html")
    different_bar = row("01-01", "01-02 10:08", "/news,000001,780.html", "/list,000002.html")
    today = row("01-02", "01-02 10:00", "/news,000001,781.html", "/list,000001.html")
    pages = [sh + sz + today, sh + different_bar, "<h1>身份验证</h1>"]
    stamp = datetime(2026, 1, 2, 11, tzinfo=ZoneInfo("Asia/Shanghai"))
    sample = read_discussion_sample(stamp, lambda page, _deadline: pages[page - 1].encode(), pace=lambda _: None)
    assert sample["previousDay"] == "2025-12-31"
    assert sample["yesterday"] == "2026-01-01"
    assert [(p["id"], p["date"], p["stockCode"]) for p in sample["items"]] == [
        ("778", "2025-12-31", "600036"), ("779", "2026-01-01", "002594"), ("780", "2026-01-01", None),
    ]
    assert sample["pages"] == 2
    assert sample["sourceRows"] == 5
    assert sample["issue"] == "source_interrupted"


def xueqiu_post(post_id, epoch, stock="SH600036"):
    return {
        "id": post_id, "user_id": "192", "create_time": epoch, "stock_code": stock,
        "discuss_type": "stock-discuss", "content": "<p>招商银行 &amp; 个股讨论</p>",
    }


def test_xueqiu_uses_same_local_minute_and_deduplicates_by_post_id(monkeypatch):
    monkeypatch.setattr(xueqiu, "_PAGE_SIZE", 2)
    calls = []

    def read_page(query, _deadline):
        calls.append(query)
        epoch = query["create_time_start"]
        if len(calls) == 1:
            rows = [xueqiu_post("1", epoch), xueqiu_post("2", epoch + 1000)]
        elif len(calls) == 2:
            rows = [xueqiu_post("2", epoch + 1000)]
        else:
            rows = [xueqiu_post("3", epoch, "HK00700")]
        return {"success": True, "data": rows}

    stamp = datetime(2026, 1, 2, 11, tzinfo=ZoneInfo("Asia/Shanghai"))
    sample = xueqiu.read_xueqiu_sample(stamp, read_page)
    assert [c["page"] for c in calls] == [1, 2, 1]
    assert all(c["create_time_end"] - c["create_time_start"] == 59_999 for c in calls)
    assert calls[2]["create_time_start"] - calls[0]["create_time_start"] == 86_400_000
    assert (sample["windowStart"], sample["windowEnd"], sample["pages"], sample["sourceRows"], sample["issue"]) == (
        "10:00", "10:01", 3, 4, None
    )
    assert [(row["id"], row["stockCode"], row["date"]) for row in sample["items"]] == [
        ("1", "600036.SH", "2025-12-31"), ("2", "600036.SH", "2025-12-31"), ("3", None, "2026-01-01")
    ]
    assert sample["items"][0]["url"] == "https://www.xueqiu.com/192/1"
    assert sample["items"][0]["title"] == "招商银行 & 个股讨论"


def test_xueqiu_keeps_partial_samples_on_page_limit_and_bad_timestamp(monkeypatch):
    monkeypatch.setattr(xueqiu, "_PAGE_SIZE", 1)
    stamp = datetime(2026, 1, 2, 11, tzinfo=ZoneInfo("Asia/Shanghai"))

    def full_page(query, _deadline):
        epoch = query["create_time_start"]
        return {"success": True, "data": [xueqiu_post(epoch + query["page"], epoch)]}

    full = xueqiu.read_xueqiu_sample(stamp, full_page)
    assert len(full["items"]) == 4
    assert full["issue"] == "page_limit_reached"

    def bad_page(query, deadline):
        if query["page"] == 2:
            return {"success": True, "data": [xueqiu_post("1", query["create_time_end"] + 1)]}
        return full_page(query, deadline)

    partial = xueqiu.read_xueqiu_sample(stamp, bad_page)
    assert len(partial["items"]) == 2
    assert partial["issue"] == "source_interrupted"
