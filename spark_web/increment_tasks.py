"""T43. Compare saved committee seats, their subjects and applicant follow-up.

Historical seats remain auditable but never appear as today's assignment.
No login binding, personal draft queue, new reminder or calendar write.
"""
from copy import deepcopy
from functools import lru_cache

from . import (agenda_rounds, agenda_status, business_records, committee_contract, committee_minutes_tasks,
               committee_tasks, execution_context, increment_sources, legacy, meeting_agenda, project_tracking,
               review_calendar as calendar, review_materials, review_matters)
from .storage import checksum

_MEMBERS = sorted(meeting_agenda.VOTING_MEMBERS | {committee_contract.LIAISON})


def _inputs(conn, week, at):
    if not conn.in_transaction:
        raise ValueError("task checks require a fixed read transaction")
    current = meeting_agenda.week_start(calendar._now(at).isoformat())
    if meeting_agenda.validate_week(week) > current:
        raise ValueError("cannot replay a future review period")
    event = calendar.get(conn, calendar.EVENT + week)
    end = calendar._cutoff(week, event)
    return dict(week=week, current=current, routes=calendar.input_routes(conn, current, at),
                event=event, expired=bool(end and calendar._now(at) >= end),
                meetings=legacy.decision_meetings(conn), tracking=project_tracking.load(),
                board=legacy.load_cache() or {})


def _dependencies(conn, inputs):
    # Shared publications, deferrals and routes can change a different week.
    # Invalidate conservatively across periods. Never inspect auth credentials.
    parts = ["spark.increment.tasks.v1", _MEMBERS, inputs]
    prefixes = ("review_matters", "review_question_marks", "review_pair", "committee_event", "committee_continuation",
                "execution_snapshot", "execution_history", "execution_settings", "forum_intake",
                "review_fetch_failure", "weekly_roster", "panel_agenda", "panel_posts",
                "pending_response", "record_done", "minutes_saved", "pre_review_decision")
    allowed = "key='panel_agenda' OR " + " OR ".join("key GLOB ?" for _ in prefixes)
    parts.extend(checksum(tuple(row)) for row in conn.execute(
        f"SELECT key,value FROM meta WHERE {allowed} ORDER BY key", tuple(p + ":*" for p in prefixes)))
    for table in ("agenda_rounds", "meeting_opinions", "async_minutes", "review_drafts", "review_draft_comments",
                  "review_draft_reviews", "applicant_floors", "live_meeting", "users"):
        columns = "username,forum_username,enabled" if table == "users" else "*"
        parts.append([table, sorted(checksum(tuple(r)) for r in conn.execute(f"SELECT {columns} FROM {table}"))])
    return checksum(parts)


def _seats(conn, week, current, routes, event, expired, meetings, tracking, board):
    opinions, rounds = agenda_rounds.weekly_context(conn, week)
    # Projection appends generated minutes to its own copy of the list.
    records = business_records.project(None, deepcopy(meetings), tracking=tracking,
                                       connection=conn, board=board, current_week=current)
    records = {r["topic_id"]: r for r in records if r["week"] == week}
    seats = {}
    for topic, info in rounds.items():
        meeting_agenda.opinion_key(topic, week)
        number = info["number"]
        if type(number) is not int or number < 1 or info["bucket"] not in agenda_rounds.BUCKETS:
            raise ValueError("invalid agenda seat")
        owner = routes.get(topic, {}).get("week", current)
        meeting_agenda.validate_week(owner)
        published = agenda_rounds.publications(conn, topic, week)
        prior = bool(info.get("prior_publication"))
        closed = agenda_rounds.closes_round(published, info)
        items = opinions.get(topic, [])
        token = checksum([agenda_rounds.read(conn, topic, week), items, published])
        info = dict(info, closed=closed, items=items, token=token)
        record = records.get(topic, {})
        execution = (execution_context.describe(conn, topic, week, meetings=meetings)
                     if info["bucket"] == "in_progress" else {})
        blocked = bool(closed or prior or expired or calendar.closed_for(event, topic)
                       or execution.get("terminal") or record.get("terminal_stage"))
        card = dict(topic_id=topic, title=info.get("title") or topic, number=number, review_week=week,
                    closed=blocked, archived=week != owner, warning=info.get("warning"))
        card.update(agenda_status.describe(conn, topic, week, info, items, execution=execution, meetings=meetings))
        if week == owner and current != owner:
            card["review_optional"] = routes[topic].get("optional", False)
        if execution:
            progress = []
            pending = review_matters.pending_members(conn, topic, week, info, execution, progress=progress)
            card.update(matter_pending=sorted(pending), matter_progress=progress)
        follow = business_records.liaison_followup(record, closed=blocked) if record else {}
        seats[topic] = (info, execution, card, follow)
    return seats, opinions, rounds


def _put(rows, member, week, topic, number, subject, value):
    key = checksum([member, week, topic, number, subject])
    if key in rows:
        raise ValueError("duplicate task or subject")
    rows[key] = checksum(value)


def _project(conn, at, inputs):
    seats, opinions, rounds = _seats(conn, **inputs)
    week = inputs["week"]
    result = {}
    for member in _MEMBERS:
        rows = result[member] = {}
        liaison = member == committee_contract.LIAISON
        cards = [dict(card, **(follow if liaison else {})) for _, _, card, follow in seats.values()]
        tasks = {name: [] for name in committee_contract.GROUPS}
        committee_tasks._ballots(tasks, cards, opinions, member, week, structured=True)
        if not liaison:
            committee_minutes_tasks.suppress_deferred(tasks, rounds=rounds, opinions=opinions, week=week, conn=conn)
        assigned = {}
        for name, group in tasks.items():
            for task in group:
                topic = task["topic_id"]
                if topic in assigned or task["week"] != week or task["number"] != rounds[topic]["number"]:
                    raise ValueError("duplicate or misrouted assignment")
                assigned[topic] = [name, task]
        for topic, (info, execution, card, _) in seats.items():
            number = info["number"]
            items = meeting_agenda.opinion_items(info["items"])
            period = agenda_rounds.period_reviews(info, items)
            suspended = review_materials.suspended(conn, topic, week)
            if suspended:
                pending = {r["username"] for r in items if r.get("decision")}
                period["pending_reviewers"] = sorted(pending.union(period["pending_reviewers"]))
            if execution:
                view = review_matters.view(conn, topic, week, info, execution, member, liaison, at, voter=not liaison)
                review_matters.include_period(period, items, view)
                for item in view["items"]:
                    _put(rows, member, week, topic, number, item["id"], [
                        item, view["can_vote"], view["can_comment"], review_matters._request_status(item["id"], execution)])
            _put(rows, member, week, topic, number, "assignment", [
                card["archived"], card["closed"], assigned.get(topic), items, period, suspended])
    return result


def full(conn, week, at):
    return _project(conn, at, _inputs(conn, week, at))


def incremental(conn, week, at, journal, sequence):
    inputs = _inputs(conn, week, at)
    dependency = _dependencies(conn, inputs)

    @lru_cache(maxsize=1)
    def build():
        return _project(conn, at, inputs)

    result = {}
    for member in _MEMBERS:
        key = week + "/" + checksum(member)
        state = increment_sources.project(journal, "tasks", key, sequence, at, dependency,
                                          lambda: build()[member])
        if state.status()["business"] != "current":
            raise ValueError("unresolved weekly committee tasks")
        result[member] = journal.rows("tasks", key)
    return result
