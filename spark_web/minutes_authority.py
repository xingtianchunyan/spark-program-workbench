"""Team-only controls for the manual route to a recorded approval.

Evidence belongs in the internal audit, never in a public note, AI prompt or ballot.
"""
from collections import Counter
from datetime import date, datetime

from . import agenda_rounds, business_records, execution_decisions, meeting_agenda
from .storage import ReviewConflict, checksum

_APPROVALS = execution_decisions.FUNDING | {
    "通过", "有条件通过", "通过评审", "通过并结项", "部分通过并结项", "关停并部分拨款",
}
_TERMS = ("decision", "budget", "funding_action", "review_scene", "milestone_id",
          "request_floor", "request_hash", *execution_decisions.GRANT_FIELDS,
          *execution_decisions.PARTIAL_INPUTS)


class ConfirmationRequired(Exception):
    def __init__(self, details):
        super().__init__("本轮没有可直接采用的线上多数。请核实线下结论及金额，或返回继续收集表态。")
        self.details = details


def require_recorder(can_confirm):
    if not can_confirm:
        raise PermissionError("正式纪要只能由联络员维护。可先草拟纪要或提交本人的评审意见。")


def _terms(week, row):
    topic = business_records.meeting_topic(row)
    return dict(week=week, topic=topic, project="" if topic else str(row.get("project") or ""),
                round=business_records.round_number(row.get("round")) or "1",
                **{key: str(row.get(key) or "").strip() for key in _TERMS})


def changes(before, after):
    """Count each row once. Unchanged historical records need no new evidence."""
    def rows(docs):
        for doc in docs:
            if doc.get("automatic"):
                continue
            week = business_records.date_week(doc.get("date"))
            for item in doc.get("resolutions") or []:
                if isinstance(item, dict):
                    terms = _terms(week, item)
                    yield (str(doc.get("id")), checksum(terms)), terms
    original = Counter(key for key, _ in rows(before))
    for key, terms in rows(after):
        if original[key]:
            original[key] -= 1
        else:
            yield terms


def _online(conn, terms):
    topic, week = terms["topic"], terms["week"]
    if not topic or not week:
        return False
    info = agenda_rounds.read(conn, topic, week)
    if (not info or info.get("warning") or info.get("closed")
            or str(info.get("number", 1)) != terms["round"]
            or agenda_rounds.closed(conn, topic, week, info)):
        return False
    scene = terms["review_scene"]
    if (info.get("execution_scene") or "") != scene:
        return False
    items = agenda_rounds.effective(conn, topic, week)
    summary = meeting_agenda.ballot_summary(items)
    if (not summary["majority"] or summary.get("budget_conflict")
            or summary.get("suggested_budget") not in (None, "", terms["budget"])):
        return False
    try:
        execution_decisions.check_vote(info["bucket"], terms["decision"], summary["majority"], scene)
    except ValueError:
        return False
    return True


def verify(conn, rows, payload):
    """Run inside the same write transaction that checks revisions and saves."""
    pending = [r for r in rows if (r["decision"] in _APPROVALS or r["funding_action"] in ("approve", "all"))
               and not _online(conn, r)]
    if not pending:
        return {}
    fingerprint = checksum(pending)
    evidence = payload.get("minutes_confirmation")
    summary = [{k: row[k] for k in ("week", "topic", "project", "round", "decision", "budget", "payout_ckb")}
               for row in pending]
    if evidence is None:
        raise ConfirmationRequired(dict(fingerprint=fingerprint, items=summary,
                                        voters=sorted(meeting_agenda.VOTING_MEMBERS)))
    if not isinstance(evidence, dict) or evidence.get("fingerprint") != fingerprint:
        raise ReviewConflict("待确认的纪要内容已变化，请重新核对")
    members = evidence.get("participants")
    if (not isinstance(members, list) or not all(isinstance(x, str) for x in members)
            or not set(members) <= meeting_agenda.VOTING_MEMBERS or len(members) != len(set(members)) or len(members) < 2):
        raise ValueError("请核对至少两名实际同意本次结论的表决委员，不能重复或由联络员代替")
    try:
        held_on = date.fromisoformat(str(evidence.get("held_on", "")))
    except ValueError:
        raise ValueError("请填写线下决议日期") from None
    if held_on > datetime.now(meeting_agenda.BEIJING).date():
        raise ValueError("线下决议日期不能晚于今天")
    proof = dict(held_on=held_on.isoformat(), participants=sorted(set(members)))
    for key, label in (("source", "线下决议来源"), ("reason", "结论及金额的确认依据")):
        value = evidence.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 1000:
            raise ValueError(f"请填写{label}，不超过 1000 字")
        proof[key] = value.strip()
    return {"offline_confirmation": dict(proof, items=summary, fingerprint=fingerprint)}


def verify_edit(conn, week, row, fields, payload):
    current = _terms(week, fields)
    if row["source"] == "manual" and _terms(week, row) == current:
        return {}
    return verify(conn, [current], payload)
