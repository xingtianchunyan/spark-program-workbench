"""Display-only title recovery by exact Talk topic ID, independent of reply week."""
import json
import re
from collections import defaultdict

from . import legacy, meeting_drafts, project_tracking, weekly_report


def usable_title(value, topic):
    title = str(value or "").strip()
    if title in {"无标题", "(无标题)", "（无标题）", "未命名项目"}:
        return ""
    if topic and (title == str(topic) or re.fullmatch(r"(?:Topic\s*)?[#＃]\s*\d+", title, re.I)):
        return ""
    return title


def _sources(conn, board, meetings, pre_reviews, tracking):
    # Never refresh the agenda or fetch individual threads while listing drafts.
    agenda = legacy.meeting_items_get(refresh_if_empty=False)
    for cards in (agenda.get("items") or {}).values():
        for card in cards or []:
            yield card.get("post_id"), card.get("title")
    for topic, signal in (agenda.get("applicant_updates") or {}).items():
        yield topic, signal.get("title")
    if board is None:
        board = legacy.load_cache()
    for post in legacy._all_cached_posts(board):
        yield post.get("id"), post.get("title")
    # A whitelisted copy may have a placeholder where the original title was known.
    for group in (board.get("all_posts") or {}).values():
        for post in group or []:
            yield post.get("id"), post.get("title")
    for key, entry in (board.get("topic_text_cache") or {}).items():
        value = entry.get("value") if isinstance(entry, dict) else None
        if isinstance(value, dict) and str(value.get("id", key)) == str(key):
            yield key, value.get("title")
    # A round without votes is absent from the minutes, but its title is still valid.
    yield from conn.execute("SELECT topic_id,json_extract(data,'$.title') FROM agenda_rounds ORDER BY week DESC")
    for item in sorted(pre_reviews, key=lambda p: p.get("week") or "", reverse=True):
        yield item.get("topic_id"), item.get("title")
    for report in conn.execute("SELECT value FROM meta WHERE key=? AND json_valid(value)", (weekly_report.META_KEY,)):
        for entry in json.loads(report[0]).get("entries") or []:
            yield entry.get("topic_id"), entry.get("title")
    yield from conn.execute("SELECT topic_id,title FROM projects")
    yield from conn.execute("SELECT topic_id,title FROM async_minutes ORDER BY id DESC")
    yield from conn.execute("SELECT topic_id,title FROM review_drafts ORDER BY id DESC")
    if tracking is None:
        tracking = project_tracking.load()
    for project in tracking.get("projects") or []:
        if isinstance(project, dict):
            yield project.get("topic_id"), project.get("name")
    if meetings is None:
        meetings = legacy.load_data().get("meetings") or []
    for meeting in sorted((m for m in meetings if isinstance(m, dict)), key=lambda m: m.get("date") or "", reverse=True):
        for res in meeting.get("resolutions") or []:
            yield meeting_drafts._topic_id(res.get("main_post_url")), res.get("project")


def fill(rows, conn, *, board=None, meetings=None, pre_reviews=(), tracking=None):
    """Fill gaps on response objects only. Leave source resolutions and draft snapshots intact."""
    missing = defaultdict(list)
    for row in rows:
        topic = str(row["topic_id"])
        if topic.isdecimal() and not usable_title(row.get("title"), topic):
            missing[topic].append(row)
    if not missing:
        return
    for key, candidate in _sources(conn, board, meetings, pre_reviews, tracking):
        topic = str(key)
        if topic in missing and (title := usable_title(candidate, topic)):
            for row in missing.pop(topic):
                row["title"] = title
            if not missing:
                return
    for topic, items in missing.items():
        for row in items:
            row["title"] = "#" + topic
