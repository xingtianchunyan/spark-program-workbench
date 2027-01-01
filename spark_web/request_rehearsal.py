"""Offline impact of a disputed automatic request. No HTTP route, SQL mutation
or active exclusion. Never replay a dismissal on a new source or primary vote.
"""
from copy import deepcopy
from threading import RLock

from . import (agenda_rounds, async_scene, committee_contract, committee_minutes_tasks, committee_tasks,
               forum_intake, increment_tasks, meeting_agenda, review_calendar as cal,
               review_evidence, review_materials, review_matters as matters, review_questions,
               review_reconcile, weekly_minutes)
from .storage import ReviewConflict, checksum


_PART = {"payment": "payment", "extension": "change", "scope": "change"}


def _identify(conn, topic, week, info, signal, state, at, meetings):
    """Return only the currently disputed parts, not whole posts or title matches."""
    source = cal.get(conn, "execution_history:" + topic)
    if (source.get("week") != week or source.get("incomplete")
            or not matters._current(conn, week, topic, at, info, signal)
            or review_materials.status(conn, topic, week)["pending"]
            or next(agenda_rounds.decision_drafts(conn, week, topic), None)
            or agenda_rounds.publications(conn, topic, week)):
        return {}
    review_reconcile.guard(conn, topic, week, archive=True)
    minutes = weekly_minutes.latest(conn, topic, week)
    if (async_scene._has_resolution(conn, topic, week, info["number"], meetings)
            or minutes and "拨款" in (minutes["outcome"] or "")):
        return {}
    archive = review_evidence._archive(conn, topic)
    posts = archive.get("posts", {})
    events = {e["floor"]: e for e in source.get("events", []) if e.get("applicant")}
    floors = matters._evidence(conn, topic, info)
    saved = state["subjects"]
    results = {}
    for key, item in matters._issued(state, signal, info).items():
        floor, kind = item["floor"], item["kind"]
        event, post = events.get(floor, {}), posts.get(str(floor), {})
        if (item.get("primary") or kind not in _PART or key in saved or matters._merged(state, key)
                or _PART[kind] not in event.get("flags", ()) or matters._request_status(key, signal) != "open"
                or post.get("restricted", True) or not event.get("digest")
                or floors.get(str(floor)) != event["digest"]
                or archive["review"]["materials"].get(str(floor)) != event["digest"]
                or info.get("execution_materials", {}).get(str(floor)) != event["digest"]):
            continue
        results[key] = dict(topic_id=topic, week=week, number=info["number"], subject=key,
                            floor=floor, kind=kind, post_id=post["post_id"], revision=post["revision"],
                            detection=event["flags"], source_version=review_questions.version(event))
    return results


def _impact(conn, topic, week, seats, opinions, rounds, state, excluded):
    # Keep the original agenda seat and all delivery ballots. Filter only
    # inferred parts after receipt / reply matching, never before it.
    info, current, card, follow = seats[topic]
    signal = deepcopy(current)
    for row in signal.get("review_items", ()):
        for key in excluded:
            floor, kind = key.split("/")
            if str(row["floor"]) == floor:
                row["matters"].pop(_PART[kind])
    # When a single flag created the apparent delivery seat, do not infer
    # cancellation of the primary or of the liaison's existing follow-up.
    primary_check = any(str(r["floor"]) == str(signal.get("request_floor"))
                        and r.get("matters") == {} for r in signal["review_items"])
    subjects = matters._issued(state, signal, info)
    progress, pending = [], {}
    missing = matters.pending_members(conn, topic, week, info, signal, progress=progress, by_subject=pending)
    card = dict(card, matter_pending=sorted(missing), matter_progress=progress)
    home = {}
    for member in increment_tasks._MEMBERS:
        liaison = member == committee_contract.LIAISON
        groups = {name: [] for name in committee_contract.GROUPS}
        committee_tasks._ballots(groups, [dict(card, **(follow if liaison else {}))],
                                 opinions, member, week, structured=True)
        if not liaison:
            committee_minutes_tasks.suppress_deferred(groups, rounds=rounds, opinions=opinions, week=week, conn=conn)
        home[member] = next((name for name, tasks in groups.items() if tasks), None)
    primary = next(key for key, row in subjects.items() if row.get("primary"))
    voted = {row["username"] for row in opinions.get(topic, ())
             if row.get("decision") in meeting_agenda.OPINION_GROUP
             and not (card.get("warning") and row.get("origin_week"))}
    pending[primary] = [] if card.get("review_optional") else sorted(meeting_agenda.VOTING_MEMBERS - voted)
    meeting = dict(subjects=list(subjects), agenda_label=card["agenda_label"],
                   progress=progress, matter_pending=sorted(missing), primary_review_required=primary_check)
    return dict(home=home, meeting=meeting, pending=pending)


class Rehearsal:
    """Transient, per-session append-only events over a fixed read transaction."""

    def __init__(self):
        self._lock = RLock()
        self._events = []

    @property
    def history(self):
        with self._lock:
            return deepcopy(self._events)

    def preview(self, conn, topic, week, actor, at, subject):
        with self._lock:
            if actor not in increment_tasks._MEMBERS or not conn.execute(
                    "SELECT 1 FROM users WHERE forum_username=? AND enabled=1 AND role IN ('operator','administrator','approver')",
                    (actor,)).fetchone():
                raise PermissionError
            inputs = increment_tasks._inputs(conn, week, at)
            seats, opinions, rounds = increment_tasks._seats(conn, **inputs)
            if topic not in seats or any(seats[topic][2][k] for k in ("closed", "archived")):
                raise ReviewConflict("已结期或不属于当前评审")
            info, signal = seats[topic][:2]
            state = matters._read(conn, week, topic)
            candidates = _identify(conn, topic, week, info, signal, state, at, inputs["meetings"])
            if subject not in candidates:
                raise ReviewConflict("仅可演练原文可核对、尚未处理的自动独立申请")
            latest = {e["subject"]: e for e in self._events if e["topic_id"] == topic and e["week"] == week}
            excluded = {k for k, e in latest.items()
                        if e["action"] == "dismiss" and e["original"] == candidates.get(k)}
            original = candidates[subject]
            action = "restore" if subject in excluded else "dismiss"
            args = (conn, topic, week, seats, opinions, rounds, state)
            before, after = _impact(*args, excluded), _impact(*args, excluded ^ {subject})
            previous = latest.get(subject, {}).get("id", "")
            version = checksum([actor, original, info["token"], state, signal, previous, action, before, after])
            return dict(action=action, version=version, before=before, after=after, previous=previous,
                        subject=subject, topic_id=topic, week=week, original=original, simulation=True)

    def record(self, conn, topic, week, actor, at, subject, *, version, action, reason):
        with self._lock:
            if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500:
                raise ValueError("请填写本次演练的纠正或撤销原因")
            result = self.preview(conn, topic, week, actor, at, subject)
            stamp = forum_intake._time(at)
            if (result["version"] != version or action != result["action"]
                    or self._events and stamp < forum_intake._time(self._events[-1]["at"])):
                raise ReviewConflict("预览、材料、时间或事项已变化，请重新核对")
            event = dict(result, actor=actor, at=at, reason=reason.strip())
            event["id"] = checksum(event)
            self._events.append(event)
            return deepcopy(event)
