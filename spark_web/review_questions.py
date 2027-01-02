"""Version-bound, reversible corrections of inferred questions only."""
from . import agenda_rounds, review_calendar as cal, review_reconcile
from .storage import ReviewConflict, checksum

PREFIX = "review_question_marks:"
ACTIONS = ("dismiss_question", "restore_question")
DISMISSED = "已标记为问题误报"


def version(event):
    return checksum([event.get("digest"), event.get("updated")])


def project(events, items, active, marks):
    # Run after matching committee replies and payment notices: a correction
    # must never redirect a reply to a different request on the same thread.
    for event in events:
        floor = event["floor"]
        item = active.get(floor)
        if (not item or item.get("change_type") == "clarify" or item["status"] != "open" or item["kind"] != "question"
                or item["matters"] != {"question": "open"} or not event.get("applicant")
                or event.get("flags") != ["question"] or not event.get("digest")):
            continue
        mark = marks.get(str(floor), {})
        if mark.get("dismissed") and mark["version"] == version(event):
            del active[floor]
            items[floor] = dict(floor=str(floor), summary=item["summary"], kind="progress",
                                scene="progress", status="reference", resolution=DISMISSED)


def controls(conn, topic, week, execution, subjects, floors):
    """Only expose current, evidenced automatic questions. Preserve manual subjects."""
    candidates = {int(r["floor"]): r for r in execution.get("review_items", ())
                  if (r.get("status") == "open" and r.get("kind") == "question" and r.get("change_type") != "clarify"
                      and r.get("matters") == {"question": "open"})
                  or (r.get("status") == "reference" and r.get("resolution") == DISMISSED)}
    if not candidates:
        return []
    source = cal.get(conn, "execution_history:" + topic)
    if source.get("week") != week or source.get("incomplete"):
        return []
    marks = cal.get(conn, PREFIX + topic)
    result = []
    for event in source.get("events", ()):
        n = event["floor"]
        if (n not in candidates or not event.get("applicant") or event.get("flags") != ["question"]
                or not event.get("digest") or floors.get(str(n)) != event["digest"]
                or f"{n}/question" in subjects):
            continue
        dismissed = candidates[n]["status"] == "reference"
        entry = dict(floor=n, dismissed=dismissed, action="restore_question" if dismissed else "dismiss_question")
        if dismissed:
            mark = marks.get(str(n), {})
            if mark.get("version") != version(event):
                continue
            entry.update(actor=mark["actor"], at=mark["at"])
        result.append(entry)
    return sorted(result, key=lambda row: -row["floor"])


def correct(store, conn, topic, week, actor, now, data, before, info):
    from . import execution_signals, legacy
    review_reconcile.guard(conn, topic, week, resolution=True)
    n = data["floor"]
    source = cal.get(conn, "execution_history:" + topic)
    event = next(e for e in source["events"] if e["floor"] == n)
    marks = cal.get(conn, PREFIX + topic)
    mark = dict(version=version(event), dismissed=data["action"] == "dismiss_question",
                actor=actor, week=week, at=now)
    marks[str(n)] = mark
    cal.put(conn, PREFIX + topic, marks)
    after = execution_signals.describe(conn, topic, week, meetings=legacy.decision_meetings(conn))
    if before.get("request_floor") != after.get("request_floor") and (
            info.get("items") or next(agenda_rounds.decision_drafts(conn, week, topic), None)):
        raise ReviewConflict("已有评审或草稿，不能用纠错切换评审依据，请先核对本轮记录")
    cal.put(conn, f"execution_snapshot:{topic}:{week}", after)
    current = agenda_rounds.read(conn, topic, week)
    current["question_revision"] = current.get("question_revision", 0) + 1
    agenda_rounds.write(conn, topic, week, current)
    store.audit_in(conn, actor, "review_matter_" + data["action"], topic, dict(floor=n, **mark))
