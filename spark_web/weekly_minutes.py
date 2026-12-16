"""Committee minutes shared by asynchronous review and the hosted meeting.

An entry is an immutable async_minutes snapshot. Only resolutions with a known
topic, phase and usable outcome are exposed to the existing meeting draft API.
No generated meetings are written to the manually edited legacy JSON.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import json
import re

from . import agenda_rounds, committee_writing, meeting_agenda

# Financial suggestions, scope changes and completion require explicit discussion.
_CHECK = re.compile(
    r"[$＄%％]|[0-9]+\s*(?:元|刀|USD|CKB)|\b(?:usd|usdt|ckb\s*payments?|budget|pay(?:ment|out)?|funding|"
    r"milestones?|conditional|scope|disagree|hold off)\b|"
    r"预算|金额|拨付|打款|拨款|付款|放款|资助|美元|美金|条件|结项|关停|终止|延期|"
    r"验收|分期|里程碑|缩减|保留|移除|去掉|分歧|异议|待核|待确认|不同意|需讨论|上会讨论", re.I)
_USD = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,2})?")


def latest(conn, topic, week):
    return conn.execute("""SELECT * FROM async_minutes WHERE topic_id=? AND week=?
                           ORDER BY id DESC LIMIT 1""", (topic, week)).fetchone()


def _snapshot(conn, topic, week):
    return meeting_agenda.opinion_snapshot(week, agenda_rounds.effective(conn, topic, week))


def _common_note(snapshot):
    """Only pre-fill a shared, public reason. Never concatenate conflicting requests."""
    if not snapshot or not snapshot["confirmed_majority"]:
        return ""
    notes = {committee_writing.public_text(i["note"]) for i in snapshot["items"]
             if i["username"] in meeting_agenda.VOTING_MEMBERS
             and meeting_agenda.OPINION_GROUP.get(i["decision"]) == snapshot["decision"]}
    notes.discard("")
    if len(notes) != 1:
        return ""
    return notes.pop()


def suggested_note(conn, topic, week):
    note = _common_note(_snapshot(conn, topic, week))
    return "" if _CHECK.search(note) else note


def _resolution(topic, info, decision, note, budget=""):
    return dict(project=info.get("title") or "#" + topic, decision=decision,
                round=str(info.get("number", 1)), budget=budget, note=committee_writing.public_text(note),
                weekly_phase=info["bucket"],
                main_post_url="https://talk.nervos.org/t/" + topic, talk_url="")


def automatic(topic, info, snapshot):
    """A quick vote records a direction, never a grant amount or payout."""
    if (not info or info.get("warning") or not snapshot or not snapshot["confirmed_majority"]
            or info.get("deferred_fingerprint") == snapshot["fingerprint"]
            or len(snapshot["votes"]) != 1):
        return None
    items = snapshot["items"]
    if any(_CHECK.search(i["note"]) or (not i["decision"] and i["note"]) for i in items):
        return None
    choice = snapshot["decision"]
    if any(i.get("origin_week") for i in items):
        # A fresh minority must not re-open an inherited result for auto-drafting.
        if sum(not i.get("origin_week") and meeting_agenda.OPINION_GROUP.get(i["decision"]) == choice
               for i in items) < 2:
            return None
    note = _common_note(snapshot)
    hint = committee_writing.CONFLICT.match(note)
    if hint and {"reject": "拒绝", "approve": "通过", "pending": "待定"}.get(
            hint[1].lower(), hint[1]) != choice:
        return None
    if not note and any(i["note"] for i in items):
        # A common vote can still conceal disagreement on conditions or reasons.
        return None
    if info["bucket"] == "in_progress":
        if not note:
            return None
        choice = "反馈"
    elif choice == "通过":
        return None
    return _resolution(topic, info, choice, note)


def _current(info, snapshot, row):
    if not snapshot or not row or not row["outcome"] or row["fingerprint"] != snapshot["fingerprint"]:
        return None
    saved = json.loads(row["opinions"])
    return _active(info, saved)


def _active(info, saved):
    resolution = saved.get("resolution")
    if (not resolution or resolution["round"] != str(info.get("number"))
            or resolution.get("weekly_phase") != info.get("bucket") or info.get("warning")
            or info.get("deferred_fingerprint") == saved.get("fingerprint")):
        return None
    return resolution


def settled(conn, topic, week):
    """Treat unchanged carried decisions as settled, but never as a new draft."""
    info = agenda_rounds.read(conn, topic, week)
    if agenda_rounds.closed(conn, topic, week, info):
        return True
    snapshot = _snapshot(conn, topic, week)
    if _current(info, snapshot, latest(conn, topic, week)):
        return True
    if not snapshot or info.get("warning"):
        return False
    if all(i.get("origin_week") for i in snapshot["items"]):
        return bool(info.get("carried_resolution"))
    return bool(automatic(topic, info, snapshot))


def carry(conn, topic, prior, old):
    """Return only an effective prior resolution with unchanged supporting votes."""
    snapshot = _snapshot(conn, topic, prior)
    if not snapshot or old.get("warning") or old.get("deferred_fingerprint") == snapshot["fingerprint"]:
        return None
    if all(i.get("origin_week") for i in snapshot["items"]):
        return old.get("carried_resolution")
    return _current(old, snapshot, latest(conn, topic, prior)) or automatic(topic, old, snapshot)


def defer(conn, topic, week):
    """Keep the vote history, but do not treat it as a finished discussion."""
    info = agenda_rounds.read(conn, topic, week)
    snapshot = _snapshot(conn, topic, week)
    if info and snapshot:
        info["deferred_fingerprint"] = snapshot["fingerprint"]
        agenda_rounds.write(conn, topic, week, info)


def confirm(conn, topic, week, member, data, now):
    """Called under the live meeting's write transaction and host/revision guard."""
    meeting_agenda.opinion_key(topic, week)
    info = agenda_rounds.read(conn, topic, week)
    if not info or agenda_rounds.closed(conn, topic, week, info):
        raise ValueError("本轮已发布或议项已变更，请刷新会议")
    snapshot = _snapshot(conn, topic, week)
    if not snapshot or not snapshot["confirmed_majority"]:
        raise ValueError("尚未形成多数，请委员确认表态或暂缓本项")
    majority = snapshot["decision"]
    decision = data.get("decision") or ("反馈" if info["bucket"] == "in_progress" else majority)
    budget = data.get("budget", "")
    note = data.get("note", "")
    if not all(isinstance(value, str) for value in (note, budget, decision)) or len(note) > meeting_agenda.OPINION_LIMIT:
        raise ValueError("请核对决议内容、预算和备注长度")
    note, budget = note.strip(), budget.strip()
    if info["bucket"] == "in_progress":
        if decision != "反馈" and (decision, majority) not in (("完成", "通过"), ("关闭", "拒绝")):
            raise ValueError("进行中项目请确认与表态一致的反馈、完成或关闭")
        if not committee_writing.public_text(note):
            raise ValueError("请记录进展反馈或结论，本轮不回复可填「暂无沟通」")
    elif ("通过" if decision == "有条件通过" else decision) != majority:
        raise ValueError("决议与多数表态不一致，请先核对或暂缓本项")
    if decision in ("通过", "有条件通过"):
        if not _USD.fullmatch(budget) or Decimal(budget) <= 0:
            raise ValueError("请手动确认批准的美元金额，最多两位小数")
    elif budget:
        raise ValueError("仅立项通过时填写批准预算")
    resolution = _resolution(topic, info, decision, note, budget)
    if info.pop("deferred_fingerprint", None) or info.get("warning"):
        # The host has explicitly checked this version of the applicant material.
        info["warning"] = ""
        agenda_rounds.write(conn, topic, week, info)
    old = latest(conn, topic, week)
    if not (_current(info, snapshot, old) == resolution and json.loads(old["opinions"]).get("confirmed_by")):
        snapshot.update(resolution=resolution, confirmed_by=member)
        conn.execute("""INSERT INTO async_minutes
            (topic_id,week,title,at,fingerprint,outcome,summary,opinions) VALUES(?,?,?,?,?,?,?,?)""",
            (topic, week, resolution["project"], now, snapshot["fingerprint"], decision, note,
             json.dumps(snapshot, ensure_ascii=False)))
    items = resolutions(conn, week)
    return dict(resolution, meeting_id="async-" + week, resolution_index=items.index(resolution))


def by_week(conn, week=None):
    groups = {}
    for row in conn.execute("""SELECT m.week,m.opinions,r.data FROM async_minutes m
        JOIN (SELECT max(id) AS last_id FROM async_minutes
              WHERE (? IS NULL OR week=?) GROUP BY week,topic_id) x ON x.last_id=m.id
        JOIN agenda_rounds r ON r.topic_id=m.topic_id AND r.week=m.week
        WHERE m.outcome<>'' ORDER BY m.id""", (week, week)):
        value = _active(json.loads(row["data"]), json.loads(row["opinions"]))
        if value:
            groups.setdefault(row["week"], []).append(value)
    return groups


def resolutions(conn, week):
    return by_week(conn, week).get(week, [])


def build(week, entries):
    end = (date.fromisoformat(week) + timedelta(days=6)).isoformat()
    return dict(id="async-" + week, date=end, title=f"委员会周纪要 · {week} 至 {end}",
                resolutions=entries, automatic=True)


def meeting(store, meeting_id):
    """Look up only the synthetic weekly id. Normal legacy lookups remain unchanged."""
    if not meeting_id or not meeting_id.startswith("async-"):
        return None
    week = meeting_agenda.validate_week(meeting_id[6:])
    with store.read_snapshot() as conn:
        result = build(week, resolutions(conn, week))
        if not result["resolutions"] and not conn.execute(
                "SELECT week FROM agenda_rounds WHERE week=? UNION SELECT week FROM async_minutes WHERE week=? LIMIT 1",
                (week, week)).fetchone():
            return None
        result["drafted_topics"] = [row[0] for row in conn.execute(
            "SELECT DISTINCT topic_id FROM review_drafts WHERE reply_week=?", (week,))]
    return result
