"""Compare independent stage observations without rewriting historical evidence."""
from collections import defaultdict
import json

from . import business_records, project_tracking, weekly_minutes

STAGES = {i.lower().replace("-", "_"): i for i in project_tracking.BUCKET_STATUS.values()}
ENDS = {"Completion", "Closure", "Rejection"}
RELATED = project_tracking.RELATED_STATUS


def normalize(value):
    if value == RELATED:
        return value
    return STAGES.get(str(value).lower().replace("-", "_"), "")


def _terminal(row):
    if row.get("status") == "待核对" or row.get("past_round"):
        return ""
    action = row.get("decision")
    if action == "因超时关停" and row.get("status") == "已发布":
        return "Closure"
    if row.get("review_scene") and action in ("通过并结项", "部分通过并结项"):
        return "Completion"
    if row.get("review_scene") and action in ("关停并部分拨款", "关停且不再拨款", "关停项目"):
        return "Closure"
    return ""


class Checks:
    """One snapshot per request. Unconfirmed opinions never drive the display."""
    def __init__(self, conn, meetings, board, *, active=None):
        self.board = board
        self.stored = {}
        self.review = {}
        self.decisions = defaultdict(set)
        if conn is None:
            return
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "projects" in tables:
            self.stored = {t: normalize(stage) for t, stage in conn.execute("SELECT topic_id,lifecycle FROM projects")}
        # Older timeline-only databases do not include the committee tables.
        if not {"agenda_rounds", "async_minutes"} <= tables:
            return
        for topic, week, bucket in conn.execute("SELECT topic_id,week,bucket FROM agenda_rounds ORDER BY week"):
            self.review[topic] = (week, normalize(bucket))
        if active is None:
            active = weekly_minutes.by_week(conn)
        resolved = {}
        # A generated weekly summary alone is not a committee confirmation.
        for topic, week, raw in conn.execute("""SELECT topic_id,week,opinions FROM async_minutes
                WHERE id IN (SELECT max(id) FROM async_minutes GROUP BY topic_id,week) AND outcome<>''"""):
            saved = json.loads(raw)
            row = saved.get("resolution")
            if (row and saved.get("confirmed_by") and row in active.get(week, ())
                    and business_records.meeting_topic(row) == topic):
                resolved[topic, week, business_records.round_number(row.get("round"))] = [row]
        manual = defaultdict(list)
        for m in meetings:
            week = business_records.date_week(m.get("date"))
            if m.get("automatic") or not week:
                continue
            for row in m.get("resolutions") or ():
                topic = business_records.meeting_topic(row)
                if topic:
                    manual[topic, week, business_records.round_number(row.get("round"))].append(row)
        resolved.update(manual)
        for (topic, week, number), rows in resolved.items():
            for row in rows:
                value = _terminal(row)
                if value:
                    self.decisions[topic].add(value)

    def check(self, topic, row):
        board = normalize(self.board.get(topic))
        tracked = normalize(row.get("current_status"))
        stored = self.stored.get(topic, "")
        week, review = self.review.get(topic, ("", ""))
        related = RELATED in (board, tracked)
        outcomes = self.decisions.get(topic, set())
        decision = next(iter(outcomes)) if len(outcomes) == 1 else ""
        reasons = []
        # A fresh label may advance a display, never revive an ended project.
        effective = decision or board or stored or tracked
        if related:
            effective = RELATED
        else:
            if len(outcomes) > 1:
                reasons.append("正式决定互相冲突，请核对所属轮次")
            if not decision:
                effective = next((s for s in (tracked, stored) if s in ENDS), effective)
            if board and tracked and board != tracked:
                reasons.append("看板阶段与项目跟踪记录不同，需核对。")
            if stored and stored != effective:
                reasons.append("业务记录与展示阶段不同")
            if decision and any(s and s != decision for s in (tracked, board)):
                reasons.append("正式决定与原阶段不同")
            if review and review != effective and effective not in ENDS:
                reasons.append("最近评审归属与展示阶段不同，请核对评审期")
            if effective in ("In-Progress", "Completion", "Closure") and tracked not in (
                    "In-Progress", "Completion", "Closure"):
                reasons.append("资金跟踪尚未对应当前阶段")
        return dict(effective=effective, tracked=tracked, board=board, stored=stored, decision=decision,
                    review=review, review_week=week, related=related, needs_review=bool(reasons), reasons=reasons)
