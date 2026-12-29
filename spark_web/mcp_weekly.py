"""Read-only MCP projection of the committee's weekly minutes.

Only the server consumes snapshot / lookup. Tool responses use field allowlists,
never raw meetings, memo fields, stored link fields or draft bodies.
"""
from datetime import date, timedelta
import json

from . import business_records, legacy, mcp_tools
from . import meeting_agenda, meeting_drafts, minutes_brief, minutes_edit, minutes_view, project_tracking
from .storage import PRE_REVIEW_META_PREFIX, checksum

_APPENDIX = "此前已发布"
_PAGE_SIZE = 10


def normalize_week(week=""):
    """Allow a meeting's Tuesday date as well as its Wednesday start."""
    if week == "":
        return mcp_tools.current()
    try:
        value = week.replace(".", "-") if isinstance(week, str) and "-" not in week else week
        if date.fromisoformat(value).isoformat() == value:
            start = meeting_agenda.week_start(value)
            _end(start)  # Guard both ends of the supported calendar.
            return start
    except (ValueError, OverflowError, TypeError):
        pass
    raise ValueError("请提供周内任一天的日期，如 2026-12-08")


def _end(week):
    return (date.fromisoformat(week) + timedelta(days=6)).isoformat()


def _pre_reviews(conn):
    # Match the web app's pre-upgrade fallback and precedence without importing
    # its global Store. The MCP process must use the caller's read transaction.
    records = {}
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key",
                                 (PRE_REVIEW_META_PREFIX + "*",)):
        item = json.loads(raw)
        if "week" not in item:
            item["week"] = meeting_agenda.report_week(dict(period=item["report_period"],
                                                            imported_at=item["report_version"] or item["created_at"]))
        identity = item["week"], item["topic_id"]
        if identity not in records or ":" in key[len(PRE_REVIEW_META_PREFIX):]:
            records[identity] = item
    return list(records.values())


def snapshot(conn):
    """Internal only. Same cached inputs, voting rules, order and draft gates as the web page."""
    meetings = [dict(m) for m in legacy.decision_meetings(conn) if isinstance(m, dict)]
    records = business_records.project(None, meetings, _pre_reviews(conn), project_tracking.load(),
                                       connection=conn, board=legacy.load_cache(), current_week=mcp_tools.current())
    groups = minutes_view.build(meetings, records, memos=minutes_edit.memos(conn))
    return dict(weeks=groups, records=records, meetings=meetings)


def _counts(group):
    main = [row for row in group["rows"] if row["status"] != _APPENDIX]
    return dict(**mcp_tools.pick(group, "session_summary"), week=group["week"], end=group["end"], total=len(main),
                selectable=sum(r["selectable"] for r in main),
                needs_reply=sum(r["needs_reply"] for r in main),
                recheck=sum(r["status"] == "待核对" for r in main),
                appendix=len(group["rows"]) - len(main))


def weeks(conn, offset=0):
    """List saved weeks in the same order as the web page."""
    return mcp_tools.page([_counts(g) for g in snapshot(conn)["weeks"]], offset)


def _week_rows(conn, week):
    data = snapshot(conn)
    group = next((g for g in data["weeks"] if g["week"] == week), None)
    records = {r["topic_id"]: r for r in data["records"] if r["week"] == week}
    return [(r, records.get(r["topic_id"], {})) for r in group["rows"]] if group else []


def lookup(conn, row_id, week=""):
    """Internal exact match, including the week and round, even for unlinked imports."""
    for row, record in _week_rows(conn, normalize_week(week)):
        if checksum(row["key"]) == row_id:
            return row, record
    raise ValueError("未找到本周该条目，请重新读取周纪要")


def _public(text, limit):
    public = minutes_brief.public_note(str(text or ""))
    # Redact before clipping so a token crossing the output limit is still hidden.
    public = mcp_tools.clean(public)
    return public if len(public) <= limit else public[:limit] + "…"


def _opinions(row, record):
    if row.get("reopen_required") or row.get("continuation_week"):
        return []
    if row["past_round"]:
        return next((p["items"] for p in record.get("past_rounds", [])
                     if str(p["number"]) == row["round"]), [])
    return record.get("opinions", [])


def _item(week, row, record, *, full=False):
    # A memo can temporarily change the display title. It must not become the
    # title, amount or wording supplied to another service.
    title = record.get("title") if row.get("memo_project") and row["source"] != "manual" else row["project"]
    active = not (row["past_round"] or row.get("reopen_required") or row.get("continuation_week")
                  or row["status"] == _APPENDIX)
    opinions = _opinions(row, record)
    drafts = record.get("drafts", []) if active else []
    tasks = record.get("tasks", []) if active else []
    template = meeting_drafts._template_choice(row)[1] if row["selectable"] else ""
    result = mcp_tools.pick(row, "topic_id phase source status selectable confirmable past_round needs_reply majority continuation_week decision_saved_at")
    result.update(mcp_tools.pick(row, "reconciled_week reconcile_required reconcile_mode material_floor material_at"))
    result.update(mcp_tools.pick(row, "terminal_stage followup_floor followup_reason followup_deferred published_floors first_notices"))
    if active:
        mcp_tools.focus_open_question(result, record)
    if active and week == mcp_tools.current():
        result.update(mcp_tools.pick(record, "review_optional agenda_label agenda_hint"))
    if active and row.get("pending_timeout") and record.get("pending_timeout"):
        result.update(mcp_tools.pick(record, "review_optional agenda_label agenda_hint"))
        result["pending_timeout"] = mcp_tools.pick(record["pending_timeout"],
            "state latest_floor latest_at request_floor requested_at due_at checked_at")
        result["can_close_timeout"] = bool(row.get("can_close_timeout") and row["confirmable"])
    result.update(week=week, row_id=checksum(row["key"]), version=row["revision"],
                  project=_public(title, 300), round=_public(row["round"], 60),
                  decision=_public(row["decision"], 80), decision_label=_public(minutes_brief.decision_label(row), 80),
                  budget=_public(row["budget"], 100), reason=_public(row["reason"], 400),
                  note=_public(row["note"], 8000 if full else 480), opinion_count=len(opinions),
                  suggested_template=template,
                  requires_grant_confirmation=bool(template and row["decision"] in ("通过", "有条件通过")),
                  followups=[t for t in tasks if row["selectable"] or not t.startswith("起草")][:12],
                  draft_count=len(drafts),
                  drafts=[mcp_tools.pick(d, "id number floor count modified unresolved reasons notices notice_format prior_round first_notice standalone publish_on published_at")
                          for d in drafts[-(20 if full else 3):]])
    # Retain the old async 'outcome' lookup, but never promote a ballot tally.
    result["outcome"] = result["decision"]
    if row.get("execution"):
        result["execution"] = mcp_tools.execution_view(row["execution"], full=full)
    for key in mcp_tools.PUBLIC_EXECUTION_FIELDS.split():
        if row.get(key):
            result[key] = _public(row[key], 12000 if full else 480)
    if row.get("prior_publication"):
        result["prior_publication"] = mcp_tools.pick(row["prior_publication"], "reply_week floor")
    if row["source"] == "carried":
        result["origin_week"] = record.get("origin_week", "")
    if full:
        result["opinions"] = [dict(mcp_tools.pick(o, "username decision counted_as updated_at origin_week submitted_week review_scene budget budget_basis"),
                                   note=_public(o.get("note"), meeting_agenda.OPINION_LIMIT))
                              for o in opinions[:10]]
    return mcp_tools.clean(result)


def rows(conn, week="", topic_id="", status="", offset=0):
    """Default to the main table. Only an explicit appendix filter includes late publications."""
    week = normalize_week(week)
    if topic_id:
        meeting_agenda.opinion_key(topic_id, week)
    items = [(r, rec) for r, rec in _week_rows(conn, week)
             if (not topic_id or topic_id == r["topic_id"])
             and (r["status"] != _APPENDIX if status in ("", "all") else r["status"] == status)]
    result = mcp_tools.page(items, offset, _PAGE_SIZE)
    result["items"] = [_item(week, r, rec) for r, rec in result["items"]]
    return dict(week=week, end=_end(week), **result)


def detail(conn, row_id, week=""):
    week = normalize_week(week)
    return _item(week, *lookup(conn, row_id, week), full=True)


def decisions(conn, topic_id, week):
    """Compact current-round context for the existing project and draft reads."""
    week = normalize_week(week)
    meeting_agenda.opinion_key(topic_id, week)
    # More than one page of historical rounds can precede the active entry.
    for row, record in _week_rows(conn, week):
        if row["topic_id"] == topic_id and not row["past_round"] and row["status"] != _APPENDIX:
            return [_item(week, row, record)]
    return []


def check(conn, week="", offset=0):
    """One queue item per current weekly row. Counts overlap and span all pages."""
    week = normalize_week(week)
    pairs = _week_rows(conn, week)
    counts = dict(total=0, ready=0, quiet=0, no_reply=0, drafted=0, published=0, recheck=0,
                  missing_link=0, missing_decision=0, needs_reply=0, followups=0, stale_drafts=0)
    queue = []
    for row, record in pairs:
        status = row["status"]
        if status == _APPENDIX:
            continue
        counts["total"] += 1
        counts["quiet"] += status == "本周无更新"
        counts["no_reply"] += status == "无需回复"
        counts["published"] += status == "已发布" or bool(row.get("published_floors"))
        counts["drafted"] += status == "已起草"
        if (row["past_round"] or row.get("reopen_required") or row.get("continuation_week")
                or status in ("本周无更新", "历史记录", "沿用", "会议中")
                or status == "已暂缓" and not (row["needs_reply"] or row.get("followup_reason"))
                or status == "已发布" and not row.get("review_scene")):
            continue

        # Tasks and drafts belong to the topic/week. Never repeat them on
        # archived rounds or on the placeholder left by a late publication.
        stale = [d for d in record.get("drafts", []) if not d["floor"] and
                 (d["modified"] or d["unresolved"] or d["reasons"] or d["notices"])]
        warnings = list(dict.fromkeys(filter(None, [record.get("warning"), *record.get("alerts", [])])))
        followups = [t for t in record.get("tasks", []) if not t.startswith(("起草", "回复 #", "核对并回复申请人"))]
        checks = dict(ready=row["selectable"], missing_link=not row["topic_id"],
                      missing_decision=not row["decision"] and status not in (
                          "已起草", "已发布", "无需回复", "等待补充材料", "等待更新", "已暂缓"),
                      needs_reply=row["needs_reply"], recheck=status == "待核对",
                      followups=bool(followups), stale_drafts=len(stale))
        flags = [name for name, value in checks.items() if value]
        if warnings:
            flags.append("warnings")
        if flags:
            for name, value in checks.items():
                counts[name] += value
            queue.append((row, record, flags, warnings, followups, stale))

    result = mcp_tools.page(queue, offset, _PAGE_SIZE)
    counts["actionable"] = result["total"]
    items = []
    for row, record, flags, warnings, followups, stale in result["items"]:
        item = mcp_tools.pick(_item(week, row, record),
            "row_id version topic_id project phase round status source decision decision_label budget "
            "reason selectable confirmable suggested_template requires_grant_confirmation "
            "review_scene execution funding_action payout_ckb needs_reply followup_floor "
            "review_optional agenda_label agenda_hint pending_timeout can_close_timeout "
            "followup_deferred followup_reason published_floors first_notices reconciled_week reconcile_required "
            "reconcile_mode material_floor material_at")
        item.update(flags=flags, warnings=[_public(w, 300) for w in warnings[:5]], followups=followups[:8],
                    stale_draft_count=len(stale), stale_drafts=[
                        mcp_tools.pick(d, "id number modified unresolved reasons notices") for d in stale[-5:]])
        items.append(mcp_tools.clean(item))
    result["items"] = items
    return dict(week=week, end=_end(week), counts=counts, **result)
