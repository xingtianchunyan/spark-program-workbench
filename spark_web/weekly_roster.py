"""Per-week attendance and ordering for minutes, independent of voting eligibility.

The meeting includes quiet projects too. Attendance alone must not imply a
request for a reply, a vote or a formal resolution.
"""
import json
import re

from . import meeting_agenda

_PREFIX = "weekly_roster:"
RECURRING = ("in_progress", "pending")
_PHASES = {"in_progress": 0, "pending": 1, "pre_review": 2, "submitted": 2}


def _board_members(classified):
    members = {}
    for phase in RECURRING:
        for post in classified.get(phase) or []:
            topic = str(post.get("id"))
            if re.fullmatch(r"[1-9][0-9]{0,14}", topic):
                members.setdefault(topic, dict(phase=phase, title=post.get("title") or ""))
    return members


def current_agenda(week, cached):
    """An in-memory list can survive the Wednesday boundary."""
    stamp = cached.get("updated_at")
    if stamp:
        try:
            if meeting_agenda.week_start(stamp) != week:
                return {}
        except (TypeError, ValueError, OverflowError):
            pass  # Older callers supplied only a freshness marker.
    return cached


def snapshot(conn, week):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (_PREFIX + week,)).fetchone()
    return json.loads(row[0]) if row else {}


def capture(conn, week, *, classified=None, panel=None, host=None, refreshed=None, quiet_pending=None):
    """Update only this week's snapshot, in the caller's write transaction."""
    key = _PREFIX + week
    data = snapshot(conn, week)
    if classified is not None:
        # Keep earlier members even if a project closes before the meeting.
        members = data.setdefault("members", {})
        members.update(_board_members(classified))
        for stage in ("rejection", "completion", "closure"):
            for post in classified.get(stage) or []:
                topic = str(post.get("id"))
                if topic in members:
                    members[topic]["terminal_stage"] = stage
    if panel is not None:
        data["panel"] = panel
    if quiet_pending is not None:
        data["quiet_pending"] = quiet_pending
    if host is not None:
        # This is the original order, before settled cards are split off.
        data["host"] = host
    if refreshed:
        waiting = data.setdefault("waiting", {})
        # Only a successfully observed, now answered topic clears the signal.
        # Missing data after restart or a partial forum fetch is inconclusive.
        for topic in refreshed.get("applicant_updates", {}):
            waiting.pop(topic, None)
        for row in (refreshed.get("items") or {}).get("in_progress", []):
            topic = str(row["post_id"])
            floor = row.get("latest_op_floor") or 0
            if row.get("overdue_7d") or (row.get("execution") or {}).get("quiet"):
                waiting.pop(topic, None)
            elif floor > 1:
                waiting[topic] = floor
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                 (key, json.dumps(data, ensure_ascii=False)))


def read(conn, board, current_week):
    """The live board may fill today's gaps only. Never replay it into history."""
    snapshots = {r["key"][len(_PREFIX):]: json.loads(r["value"])
                 for r in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'weekly_roster:*'")}
    # Preserve the last pre-upgrade display order if known, for that week only.
    saved = conn.execute("SELECT value FROM meta WHERE key='panel_agenda'").fetchone()
    if saved:
        panel = json.loads(saved[0])
        if panel.get("week"):
            snapshots.setdefault(panel["week"], {}).setdefault(
                "panel", [topic for ids in panel.get("order", {}).values() for topic in ids])
    if current_week:
        members = snapshots.setdefault(current_week, {}).setdefault("members", {})
        members.update(_board_members((board or {}).get("classified") or {}))
    slots, order, waiting = {}, {}, {}
    for week, data in snapshots.items():
        members = data.get("members", {})
        for topic, card in members.items():
            slots[week, topic] = card
        for rank, topic in enumerate([*data.get("host", []), *data.get("panel", []), *members]):
            order.setdefault((week, topic), rank)
        for topic, floor in data.get("waiting", {}).items():
            waiting[week, topic] = floor
    return slots, order, waiting


def initial_number(week, phase, previous, posts):
    """Preview the first round number before agenda synchronization."""
    prior = max((w for w in previous if w < week), default="")
    if not prior:
        return 1
    old = previous[prior]
    boundary = any(prior <= post["reply_week"] <= week
                   and post["post_id"] not in old.get("handled_posts", ()) for post in posts)
    return old.get("number", 1) + int(phase == "in_progress" or old["bucket"] != phase or boundary)


def order_key(row, records):
    record = records.get(row["topic_id"], {})
    return _PHASES.get(row["phase"] or record.get("phase"), 3), record.get("agenda_order", float("inf"))
