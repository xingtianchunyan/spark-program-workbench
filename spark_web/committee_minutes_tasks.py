"""Read-only v1 deferral checks and liaison tasks for active minutes.

Do not look for tasks by searching historical meetings or matching title text. A
minutes key is minted by minutes_view and remains tied to its original week.
"""
import re

from . import agenda_rounds, business_records, committee_contract, meeting_agenda, minutes_view, review_calendar


def _key(row):
    return row["week"], row["topic_id"], str(row["number"])


def suppress_deferred(tasks, *, rounds, opinions, week, conn):
    """Avoid outstanding-vote reminders on explicitly deferred, unchanged ballots.

    The panel has already resolved opinions for each topic's owner week. The
    current-week rounds map, in contrast, does not include those older rounds.
    """
    def deferred(task):
        if task["kind"] != "vote" or task.get("independent_pending"):
            return False
        owner, topic, number = _key(task)
        info = rounds.get(topic, {}) if owner == week else agenda_rounds.read(conn, topic, owner)
        if "deferred_fingerprint" not in info or number != str(info["number"]):
            return False
        snapshot = meeting_agenda.opinion_snapshot(owner, opinions.get(topic, ()))
        return info["deferred_fingerprint"] == (snapshot["fingerprint"] if snapshot else "")

    for group in ("vote", "waiting"):
        tasks[group][:] = [task for task in tasks[group] if not deferred(task)]


def _progress(record):
    opinions = {o["username"]: o for o in record.get("opinions", ())}
    voters = meeting_agenda.VOTING_MEMBERS
    valid = {name for name, item in opinions.items()
             if item.get("decision") in meeting_agenda.OPINION_GROUP
             and not (record.get("warning") and item.get("origin_week"))}
    missing = sorted(voters - valid)
    comments = [name for name in missing if opinions.get(name, {}).get("note")
                and not opinions[name].get("decision")]
    own = opinions.get(committee_contract.LIAISON, {})
    return missing, comments, own


def _action(row, missing):
    # Only project actual minutes decisions. Never derive a reply from the fact
    # that votes were cast, or turn a meeting deferral into an automatic draft.
    if row["status"] in ("已暂缓", "待核对"):
        return row["status"], row["reason"]
    if (row["status"] in ("待表决", "待定论 · 需回复")
            and not missing and not row["majority"]):
        return "待讨论", "表决已齐但未形成多数，请安排讨论"
    return None


def enrich(tasks, *, records, meetings, week, conn):
    """Merge minutes work by (owner week, topic, round). Never merge a draft."""
    routes = review_calendar.input_routes(conn, week)
    active = {(r["week"], r["topic_id"]): r for r in records
              if r["week"] == routes.get(r["topic_id"], {}).get("week", week)}
    if not active:
        return
    weeks = {owner for owner, _ in active}
    sources = [m for m in meetings if business_records.date_week(m.get("date")) in weeks]
    # Do not read private weekly memos. They do not change the status or key.
    groups = minutes_view.build(sources, active.values())
    existing = {_key(row): row for row in tasks["followup"] if row["kind"] == "vote"}
    waiting = {_key(row): row for row in tasks["waiting"] if row["kind"] == "vote"}
    moved = set()
    for group in groups:
        owner = group["week"]
        for entry in group["rows"]:
            topic, number = entry["topic_id"], entry["round"]
            record = active.get((owner, topic))
            if (not record or entry["past_round"] or entry.get("reopen_required")
                    or not re.fullmatch(r"[1-9][0-9]{0,14}", number) or record.get("terminal_stage")
                    or record.get("live_pending") or record.get("prior_publication")):
                continue
            missing, comments, own = _progress(record)
            action = _action(entry, missing)
            if not action:
                continue
            status, reason = action
            key = owner, topic, number
            applicant = existing.get(key)
            task = applicant or waiting.get(key)
            if task is None:
                task = dict(kind="vote", topic_id=topic, title=record.get("title") or "#" + topic,
                            week=owner, number=int(number), missing=missing, comment_only=comments,
                            vote_state="commented" if own.get("note") else "none",
                            inherited=bool(own.get("origin_week")), followup_deferred=False)
            if not applicant:
                task["next"] = reason
                tasks["followup"].append(task)
            task.update(status=status, meeting_deferred=bool(record.get("deferred")),
                        followup_kind="both" if applicant else "minutes",
                        minutes_key=entry["key"], minutes_reason=reason)
            moved.add(key)
    tasks["waiting"][:] = [row for row in tasks["waiting"]
                          if row["kind"] != "vote" or _key(row) not in moved]
