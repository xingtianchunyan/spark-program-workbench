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

from . import agenda_rounds, committee_writing, execution_decisions, execution_context, execution_funds, meeting_agenda, meeting_drafts

# Financial suggestions, scope changes and completion require explicit discussion.
FINANCIAL = re.compile(
    r"[$＄¥￥%％]|\d\s*(?:元|刀|u(?![a-z])|CKB)|CKB\s*\d|"
    r"(?<![a-z])(?:usd[tc]?|ckb\s*payments?|budget|pay(?:ment|out)?|paid|funding|disburs\w*)(?![a-z])|"
    r"(?:^|建议|改为|降至|调整为)\s*\d[\d,.]*\s*(?:[kw万千])?(?:[。；;，,]|$)|"
    r"预算|金额|资金|拨付|打款|拨款|付款|放款|支付|资助|美元|美金|美刀|人民币|首款|尾款|分期|百分之", re.I)
_CHECK = re.compile(
    r"(?<![a-z])(?:milestones?|conditional|scope|disagree|hold off|exclude[ds]?|remove[ds]?)(?![a-z])|"
    r"条件|结项|关停|关闭项目|终止|延期|验收|里程碑|交付范围|范围(?:变更|调整)|"
    r"(?:变更|调整|扩大|缩小).{0,10}范围|缩减|保留|移除|去掉|删[去除掉]|排除|仅限|"
    r"分歧|异议|待核|待确认|不同意|需讨论|上会讨论|再议|反对|改票|撤回|\[\[", re.I)
_QUALIFIER = re.compile(
    r"无需|不必|不要|不需|不应|不用|不建议|不支持|没必要|暂不|不再|暂无沟通|"
    r"(?<![a-z])(?:no|not|never|without)(?![a-z])", re.I)
_BALLOT_ONLY = re.compile(
    r"我?(?:建议|同意|支持)?(?:通过|拒绝|待定|approve|reject|pending)|"
    r"我?(?:同意|支持|赞成)|无意见|没(?:有)?意见|没问题|ok|lgtm", re.I)
_USD = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,2})?")
# A shared "通过" ballot alone may refer to either payment or review. Promote
# only an unqualified, explicit milestone result agreed in the public notes.
_MILESTONE_PASS = re.compile(
    r"(?:(?:第?[0-9一二三四五六七八九十]+[个期]?)?里程碑(?:[0-9一二三四五六七八九十]+)?|"
    r"milestone[0-9]*|m[0-9]+)(?:通过(?:评审|验收)?|(?:评审|验收)通过|passed)", re.I)


def latest(conn, topic, week):
    return conn.execute("""SELECT * FROM async_minutes WHERE topic_id=? AND week=?
                           ORDER BY id DESC LIMIT 1""", (topic, week)).fetchone()


def _snapshot(conn, topic, week):
    return meeting_agenda.opinion_snapshot(week, agenda_rounds.effective(conn, topic, week))


def _sentences(note, choice):
    """Compare whole sentences only. A shared substring can reverse a negation."""
    sentences = {}
    for part in re.split(r"(?<=[。；;！？!?])|(?<=\.)\s+|\n+", note):
        part = part.strip()
        hint = committee_writing.CONFLICT.match(part)
        if hint and {"reject": "拒绝", "approve": "通过", "pending": "待定"}.get(
                hint[1].lower(), hint[1]) != choice:
            return None
        key = " ".join(part.rstrip("。；;！!.").split()).casefold()
        key = re.sub(r"(?<=[一-鿿]) | (?=[一-鿿])", "", key)
        key = re.sub(r"^(?:请|建议)(?=补充|提供|更新|继续|提交|说明)", "", key)
        if key and not _BALLOT_ONLY.fullmatch(key):
            sentences.setdefault(key, part)
    return sentences


def _common_note(snapshot):
    """None requires review. An empty string records only the shared vote."""
    from .live_meeting import MEMBERS

    if not snapshot or not snapshot["confirmed_majority"] or len(snapshot["votes"]) != 1:
        return None
    notes = []
    for item in snapshot["items"]:
        raw = item["note"]
        if not raw:
            continue
        if (item["username"] not in meeting_agenda.VOTING_MEMBERS
                or meeting_agenda.OPINION_GROUP.get(item["decision"]) != snapshot["decision"]
                or FINANCIAL.search(raw) or _CHECK.search(raw)):
            return None
        text = committee_writing.public_text(raw)
        if not text or any(member in text.casefold() for member in MEMBERS):
            return None
        notes.append(text)
    if not notes:
        return ""
    parts = [_sentences(note, snapshot["decision"]) for note in notes]
    if None in parts:
        return None
    # Never discard a qualification or a request to withhold a reply.
    if len(notes) < 2 or any(s.keys() != parts[0].keys() for s in parts):
        if any(_QUALIFIER.search(n) or meeting_drafts.NO_REPLY.search(n) for n in notes):
            return None
    # A silent second vote endorses the direction, not a single member's wording.
    if len(notes) < 2:
        return ""
    if len(set(notes)) == 1 and parts[0]:
        return notes[0]
    common = []
    for key in parts[0]:
        if all(key in s for s in parts):
            # Keep a recommendation tentative even where another voter said "please".
            common.append(next((s[key] for s in parts if s[key].startswith("建议")), parts[0][key]))
    return "\n".join(common)


def suggested_note(conn, topic, week):
    return _common_note(_snapshot(conn, topic, week)) or ""


def _resolution(topic, info, decision, note, budget=""):
    row = dict(project=info.get("title") or "#" + topic, decision=decision,
               round=str(info.get("number", 1)), budget=budget, note=committee_writing.public_text(note),
               weekly_phase=info["bucket"],
               main_post_url="https://talk.nervos.org/t/" + topic, talk_url="")
    if decision == "拒绝":
        # A shared note or majority never grants permission to invite a new application.
        row["resubmission"] = "unspecified"
    return row


def _milestone_pass(snapshot):
    if snapshot["decision"] != "通过":
        return ""
    agreements = {}
    for item in snapshot["items"]:
        text = item["note"].strip()
        if not text:
            continue
        key = "".join(text.rstrip("。！!.").split()).casefold()
        if item["decision"] != "通过" or not _MILESTONE_PASS.fullmatch(key):
            return ""
        agreements[item["username"]] = (key, text)
    if len(agreements) >= 2 and len({key for key, _ in agreements.values()}) == 1:
        return next(iter(agreements.values()))[1]
    return ""


def preserve_skipped_ballot(conn, topic, week):
    """Don't turn a live majority into a resolution when the cursor moves on.

    A quiet card with no majority needs no write at all. The guard only
    matches these exact ballots in this round, so edits and new rounds can
    be evaluated normally. Explicit confirmation remains available.
    """
    snapshot = _snapshot(conn, topic, week)
    if snapshot and snapshot["confirmed_majority"]:
        info = agenda_rounds.read(conn, topic, week)
        info["skipped_ballot"] = [info["number"], snapshot["fingerprint"]]
        agenda_rounds.write(conn, topic, week, info)


def automatic(topic, info, snapshot):
    """A quick vote records a direction, never a grant amount or payout."""
    if (not info or info.get("warning") or not snapshot or not snapshot["confirmed_majority"]
            or info.get("deferred_fingerprint") == snapshot["fingerprint"]
            or info.get("skipped_ballot") == [info.get("number"), snapshot["fingerprint"]]
            or len(snapshot["votes"]) != 1):
        return None
    items = snapshot["items"]
    choice = snapshot["decision"]
    if any(i.get("origin_week") for i in items):
        # A fresh minority must not re-open an inherited result for auto-drafting.
        if sum(not i.get("origin_week") and meeting_agenda.OPINION_GROUP.get(i["decision"]) == choice
               for i in items) < 2:
            return None
    if info["bucket"] == "in_progress":
        scene = info.get("execution_scene")
        if scene:
            # Only unambiguous communications can finish without a host.
            if choice not in ("暂无沟通", "提醒更新", "肯定与鼓励", "回应问题") or scene != "progress":
                return None
            note = _common_note(snapshot)
            if note is None or (not note and choice in ("肯定与鼓励", "回应问题")):
                return None
            row = _resolution(topic, info, choice, note)
            row["review_scene"] = scene
            if choice == "回应问题":
                if info.get("execution_ambiguous"):
                    return None
                row.update(info.get("execution_request") or {})
            if choice == "提醒更新":
                row["reminder_level"] = info.get("execution_reminder", "gentle")
                if row["reminder_level"] == "final":
                    return None
            return execution_decisions.check_record(row)
        note = _milestone_pass(snapshot)
        return _resolution(topic, info, "通过评审", note) if note else None
    note = _common_note(snapshot)
    if note is None or choice == "通过":
        return None
    return _resolution(topic, info, choice, note)


def _current(info, snapshot, row):
    if not row or not row["outcome"] or row["fingerprint"] != (snapshot or {}).get("fingerprint", ""):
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
    from . import review_materials
    saved = latest(conn, topic, week)
    if (not (saved and json.loads(saved["opinions"]).get("confirmed_by"))
            and review_materials.suspended(conn, topic, week)):
        return False
    current = _current(info, snapshot, saved)
    if current:
        return current["decision"] != execution_decisions.INTERIM
    if not snapshot or info.get("warning"):
        return False
    if all(i.get("origin_week") for i in snapshot["items"]):
        return bool(info.get("carried_resolution"))
    from . import review_reconcile
    link = review_reconcile.links(conn).get((week, topic))
    if link:
        return link["has_decision"] and not link["review_required"]
    return bool(automatic(topic, info, snapshot))


def carry(conn, topic, prior, old):
    """Return only an effective prior resolution with unchanged supporting votes."""
    if old.get("bucket") == "in_progress":
        return None  # A new execution week always starts a fresh review.
    snapshot = _snapshot(conn, topic, prior)
    if not snapshot or old.get("warning") or old.get("deferred_fingerprint") == snapshot["fingerprint"]:
        return None
    if all(i.get("origin_week") for i in snapshot["items"]):
        return old.get("carried_resolution")
    from . import review_reconcile
    current = _current(old, snapshot, latest(conn, topic, prior))
    if (prior, topic) in review_reconcile.links(conn):
        return current
    return current or automatic(topic, old, snapshot)


def defer(conn, topic, week, *, only_with_opinions=False):
    """Keep the vote history, but do not treat it as a finished discussion."""
    info = agenda_rounds.read(conn, topic, week)
    snapshot = _snapshot(conn, topic, week)
    if info and (snapshot or (not only_with_opinions and info["bucket"] in ("in_progress", "pending"))):
        info["deferred_fingerprint"] = snapshot["fingerprint"] if snapshot else ""
        agenda_rounds.write(conn, topic, week, info)


def confirm(conn, topic, week, member, data, now):
    """Called under the live meeting's write transaction and host/revision guard."""
    meeting_agenda.opinion_key(topic, week)
    from . import review_reconcile, review_materials
    review_materials.guard(conn, topic, week)
    review_reconcile.guard(conn,topic,week,resolution=True)
    info = agenda_rounds.read(conn, topic, week)
    if not info or agenda_rounds.closed(conn, topic, week, info):
        raise ValueError("本轮已发布或议项已变更，请刷新会议")
    snapshot = _snapshot(conn, topic, week)
    majority = snapshot["decision"] if snapshot and snapshot["confirmed_majority"] else ""
    phase = info["bucket"]
    decision = data.get("decision", "" if phase == "in_progress" else majority)
    budget = data.get("budget", "")
    note = data.get("note", "")
    if not all(isinstance(value, str) for value in (note, budget, decision)) or len(note) > meeting_agenda.OPINION_LIMIT:
        raise ValueError("请核对决议内容、预算和备注长度")
    note, budget = note.strip(), budget.strip()
    if not majority and not decision:
        raise ValueError("尚未形成多数，请委员确认表态或暂缓本项")
    scene = data.get("review_scene", "")
    if phase == "in_progress" and (scene or info.get("execution_scene")):
        context = execution_context.describe(conn, topic, week)
        if scene != context["scene"]:
            raise ValueError("评审事项已变化，请按当前事项重新确认")
        if context.get("legacy"):
            raise ValueError("请切换评审事项并按新选项重新表决")
    execution_decisions.check_vote(phase, decision, majority, scene)
    if phase == "in_progress" and not scene:
        execution_decisions.check_execution(decision, budget, note)
        if decision == execution_decisions.INTERIM:
            # Only acknowledge receipt. The submitted opinions stay in the
            # snapshot, but an old form's private notes are not a resolution.
            note = ""
        if decision == "反馈" and not committee_writing.public_text(note):
            raise ValueError("请记录进展反馈或结论，本轮不回复可填「暂无沟通」")
    elif scene:
        if decision == execution_decisions.INTERIM:
            note = ""
    elif decision in ("通过", "有条件通过"):
        if not _USD.fullmatch(budget) or Decimal(budget) <= 0:
            raise ValueError("请手动确认批准的美元金额，最多两位小数")
    elif budget:
        raise ValueError("仅立项通过时填写批准预算")
    resolution = _resolution(topic, info, decision, note, budget)
    from . import pending_timeout
    if decision == pending_timeout.DECISION:
        pending_timeout.bind(conn, topic, week, resolution, majority)
    options = {key: data[key] for key in execution_decisions.REPLY_FIELDS if key in data}
    if scene:
        primary = execution_context.primary_request(context)
        if primary.get("request_floor"):
            options.setdefault("request_floor", primary["request_floor"])
        if options.get("request_floor") == primary.get("request_floor") and primary.get("request_summary"):
            options.setdefault("request_summary", primary["request_summary"])
        resolution = execution_context.with_request(dict(resolution, **options), context)
        resolution = execution_decisions.check_record(resolution)
        if resolution["funding_action"] in ("approve", "all"):
            execution_funds.validate_snapshot(conn, topic, resolution, week=week)
        info["execution_scene"] = scene
        agenda_rounds.write(conn, topic, week, info)
    else:
        resolution.update(execution_decisions.recorded_options(dict(resolution, **options)))
    if "deferred_fingerprint" in info or "skipped_ballot" in info or info.get("warning"):
        # The host has explicitly checked this version of the applicant material.
        info.pop("deferred_fingerprint", None)
        info.pop("skipped_ballot", None)
        info["warning"] = ""
        agenda_rounds.write(conn, topic, week, info)
    old = latest(conn, topic, week)
    if not (_current(info, snapshot, old) == resolution and json.loads(old["opinions"]).get("confirmed_by")):
        # Preserve an explicitly empty ballot set. No fabricated member, vote,
        # or majority, and the fingerprint matches the weekly row without votes.
        if not snapshot:
            snapshot = dict(week=week, items=[], votes={}, leaning_votes={}, decision="",
                            confirmed_majority=False, suggested_decision="", conflict=False, fingerprint="")
        snapshot.update(resolution=resolution, confirmed_by=member)
        conn.execute("""INSERT INTO async_minutes
            (topic_id,week,title,at,fingerprint,outcome,summary,opinions) VALUES(?,?,?,?,?,?,?,?)""",
            (topic, week, resolution["project"], now, snapshot["fingerprint"], decision, note,
             json.dumps(snapshot, ensure_ascii=False)))
    items = resolutions(conn, week)
    return dict(resolution, meeting_id="async-" + week, resolution_index=items.index(resolution))


def uses_published_votes(saved, post):
    return bool(post and any(i.get("origin_week") and i["origin_week"] <= post["reply_week"]
                             for i in saved["items"]))


def by_week(conn, week=None, *, published=None):
    from . import review_reconcile, review_materials
    associations = review_reconcile.links(conn)
    groups = {}
    if published is None:
        published = agenda_rounds.publication_index(conn)
    for row in conn.execute("""SELECT m.topic_id,m.week,m.opinions,r.data FROM async_minutes m
        JOIN (SELECT max(id) AS last_id FROM async_minutes
              WHERE (? IS NULL OR week=?) GROUP BY week,topic_id) x ON x.last_id=m.id
        JOIN agenda_rounds r ON r.topic_id=m.topic_id AND r.week=m.week
        WHERE m.outcome<>'' ORDER BY m.id""", (week, week)):
        info, post = agenda_rounds.project_carry(json.loads(row["data"]), row["week"],
                                                 published.get(row["topic_id"], ()))
        saved = json.loads(row["opinions"])
        if uses_published_votes(saved, post):
            continue
        linked = associations.get((row["week"], row["topic_id"]))
        if linked and row["week"] == linked["later"]:
            continue
        value = _active(info, saved)
        if value and not saved.get("confirmed_by") and review_materials.suspended(conn, row["topic_id"], row["week"]):
            continue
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
        result["drafted_topics"] = list(dict.fromkeys(
            topic for topic, _ in agenda_rounds.decision_drafts(conn, week)))
    return result
