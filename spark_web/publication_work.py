"""Draft publication planning. No timer, queue state or plan date can publish a post."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

from . import agenda_rounds, meeting_agenda


def today(now=None):
    timestamp = dt.datetime.fromisoformat(now.replace("Z", "+00:00")) if now else dt.datetime.now(dt.timezone.utc)
    return timestamp.astimezone(meeting_agenda.BEIJING).date().isoformat()


def plan_day(value):
    if value == "":
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return dt.date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise ValueError("请填写有效的北京时间计划发帖日期，或清空日期")


def dates(row, now=None):
    planned = row.get("publish_on")
    published = row.get("published_at")
    try:
        week = meeting_agenda.week_start(published) if published else ""
    except ValueError:
        week = ""
    due = ""
    if planned and not row.get("published_post_id"):
        day = today(now)
        due = "逾期" if planned < day else "今日计划" if planned == day else "已排期"
    return dict(publish_due=due, published_week=week)


def materials(info):
    """Exclude review-week/round metadata, which can change without a forum edit."""
    fields = {k: info[k] for k in ("body", "floor", "latest_hash", "execution_materials") if info.get(k)}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest() if fields else ""


def capture(conn, topic, week):
    rows = agenda_rounds.effective(conn, topic, week)
    op = meeting_agenda.opinion_snapshot(week, rows) or {}
    return json.dumps(dict(op=op.get("fingerprint", ""), materials=materials(agenda_rounds.read(conn, topic, week))))


def changes(anchor, current_opinion, current_material, *, already_compared=False):
    if not anchor:
        return []
    old = json.loads(anchor)
    notices = []
    if not already_compared and old["op"] != current_opinion:
        notices.append("本期委员意见已更新，请核对回复措辞和金额")
    if current_material and old["materials"] != current_material:
        notices.append("申请人材料已更新，请核对新楼层和修订")
    return notices


def progress(item, doc):
    """Shared by the personal queue and cross-week worklist. A review is not approval."""
    if doc.get("published_post_id"):
        return "已发布"
    if doc.get("publication_candidates") not in (None, "", "[]"):
        return "待核对发布关联"
    if item.get("reasons") or item.get("notices"):
        return "依据变化待复核"
    if item.get("unresolved") or item.get("modified"):
        return "待改或复审"
    if doc.get("viewer_status") == "pending":
        return "待我审阅"
    if (doc.get("my_review") or {}).get("automatic"):
        return "审阅到期未表态"
    if not item.get("count") and not doc.get("approvals"):
        return "待委员审阅"
    return "已审待发"


def agenda_choices(weeks):
    """Only projected, presently selectable resolutions can be used to backfill a draft."""
    result = []
    for week in weeks:
        for row in week["rows"]:
            if (row.get("selectable") and row.get("topic_id") and row.get("meeting_id")
                    and not row.get("past_round") and row.get("decision")):
                result.append(dict(week=week["week"], **{k: row[k] for k in
                    ("topic_id", "project", "key", "revision", "decision", "round", "meeting_id")}))
    return result


def decorate(documents, records):
    states = {item["id"]: item for record in records for item in record.get("drafts", [])}
    for doc in documents:
        item = states.get(doc["id"], {})
        doc["publish_stage"] = progress(item, doc)
        doc["reviewed_members"] = item.get("count", 0)
        doc["publication_alerts"] = item.get("reasons", []) + item.get("notices", [])
        doc.pop("publication_candidates", None)
