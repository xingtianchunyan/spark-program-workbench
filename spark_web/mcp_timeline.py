"""Read-only dated fields and normalized funding. Never send free text, identities or internal notes."""
import re

from . import legacy, project_tracking as tracking, timeline_history, tracking_review as review
from .tracking_dates import FIELDS, date_string

STATES = {*tracking.BUCKET_STATUS.values(), tracking.RELATED_STATUS, "Unknown"}
KINDS = {"import", "manual", "reviewed", "committee"}
PAGE = 15


def board_statuses():
    board = legacy.load_cache()
    return tracking._board_posts(board)[1] if board else {}


def snapshot_version(state, statuses):
    return review._key([state, statuses])


def _date(value):
    if value is None or value == "":
        return ""
    return value if isinstance(value, str) and date_string(value) == value else "invalid"


def _floor(value):
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,8}", str(value)) else None


def _project(row, board):
    from .timeline_maintenance import eligibility
    status = row.get("current_status")
    result = dict(topic_id=str(row["topic_id"]), current_status=status if status in STATES else "Unknown",
                  board_status=board, proposal_date=_date(row.get("proposal_date")),
                  **{field: _date(row.get(field)) for field in FIELDS})
    sources, decisions, events, changes = {}, {}, [], []
    for field in FIELDS:
        source = (row.get("date_sources") or {}).get(field)
        if source:
            kind = source.get("kind")
            sources[field] = kind if kind in KINDS else "unknown"
        decision = (row.get("date_reviews") or {}).get(field)
        if decision:
            state = decision.get("status")
            decisions[field] = state if state in review.ACTIONS.values() else "unknown"
    for e in row.get("stages") or []:
        if e.get("status") in STATES and e["status"] != "Submitted" and _floor(e.get("post_number")):
            events.append(dict(status=e["status"], floor=_floor(e["post_number"]), date=_date(e.get("date"))))
    for e in row.get("date_review_log") or []:
        if e.get("field") in FIELDS and e.get("action") in (*review.ACTIONS, "undo"):
            changes.append(dict(field=e["field"], action=e["action"], before=_date(e.get("before")),
                                after=_date(e.get("after")), day=date_string(e.get("at")),
                                reversible=review._can_undo(row, e, board)))
    result.update(date_sources=sources, decisions=decisions, history_count=len(row.get("date_review_log") or []),
                  history=changes[-5:], stage_count=len(events), stages=events[:20],
                  weekdays=[v["weekday"] for v in row.get("update_schedule") or []
                            if isinstance(v, dict) and v.get("weekday") in tracking.WEEKDAYS][:7],
                  manual_weekdays=bool(row.get("manual_update_weekdays")),
                  correction_check=eligibility(row, board))
    result["history_check"] = timeline_history.check(row, board)
    if (not board or board == status) and (facts := timeline_history.facts(result["topic_id"], status)):
        # Use only fixed public references, never descriptions or links from disk.
        result["historical"] = {k: v for k, v in facts.items() if k != "note"}
    return result


def query(conn, grant, topic_id="", offset=0, version=""):
    if grant["member"] != "xingtianchunyan" or not conn.execute(
            "SELECT 1 FROM users WHERE username=? AND enabled=1 AND role IN ('operator','admin')",
            (grant["owner"],)).fetchone():
        raise PermissionError("时间线原始日期仅限已授权的工作台联络员查看")
    if offset < 0 or (topic_id and not re.fullmatch(r"[1-9][0-9]{0,17}", topic_id)):
        raise ValueError("请检查主题编号和分页起点")
    if not tracking.PROJECT_TRACKING_PATH.is_file():
        raise ValueError("尚无时间线快照，不能视为空表")
    # The strict loader rejects unreadable files and duplicate IDs. It never saves.
    state = tracking.load(for_update=True)
    rows = state["projects"]
    if not all(re.fullmatch(r"[1-9][0-9]{0,17}", str(r["topic_id"])) for r in rows):
        raise ValueError("时间线主题编号异常，已停止查询")
    statuses = board_statuses()
    from .stage_consistency import Checks
    meetings = legacy.decision_meetings(conn)
    checks = Checks(conn, meetings, statuses)
    projections = {str(r["topic_id"]): checks.check(str(r["topic_id"]), r) for r in rows}
    key = review._key([snapshot_version(state, statuses), projections, meetings])
    if version and version != key:
        raise ValueError("时间线或看板已变化，请从第一页重新核对")
    completed = [str(r["topic_id"]) for r in rows if r.get("current_status") == "Completion"
                 and statuses.get(str(r["topic_id"]), "Completion") == "Completion"]
    groups = {timeline_history.COMPLETED_BY_TOPIC.get(t, t) for t in completed}
    if topic_id:
        rows = [r for r in rows if str(r["topic_id"]) == topic_id]
    from . import tracking_funding
    stop = offset + PAGE
    items = []
    for row in rows[offset:stop]:
        status = statuses.get(str(row["topic_id"]), "")
        item = _project(row, status)
        item["stage_check"] = projections[str(row["topic_id"])]
        view = tracking_funding.presentation(row, status, conn=conn, meetings=meetings,
                                              projects=state["projects"])
        if view:
            item["funding"] = {field: {k: view[field][k] for k in
                               ("value", "unit", "source", "manual", "conflict", "extra")}
                               for field in tracking_funding.UNITS}
            item["funding"]["verified_count"] = view["verified_count"]
            if "round_id" in view:
                funding = item["funding"]
                funding.pop("approved")
                funding.update(round_id=view["round_id"], applicable=view["applicable"])
                if view["paid"].get("assets"):
                    funding["paid"]["assets"] = view["paid"]["assets"]
        items.append(item)
    return dict(version=key, total=len(rows), next_offset=stop if stop < len(rows) else None,
                snapshot_counts=dict(completed_topics=len(completed), completed_projects=len(groups)),
                board_available=bool(statuses), items=items)
