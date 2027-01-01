"""Private opinion-to-text links. Never merge quotes into the ballot or generated prose."""
import json

from . import (agenda_rounds, evidence_links, execution_context, mcp_access, meeting_agenda,
               payment_guard, reference_text, review_calendar, review_matters, review_thread)
from .storage import ReviewConflict, checksum


FIELDS = {"references", "reference_context", "reference_confirmations"}
PREFIX = "review_refs:"


def patch(data, committee):
    """An omitted selection preserves it. Only a version-checked [] removes it."""
    if not FIELDS.intersection(data):
        return None
    if not committee:
        raise PermissionError("仅限委员会成员引用评审材料")
    if ("references" not in data or not isinstance(data.get("reference_context"), str)
            or not review_thread.HASH.fullmatch(data["reference_context"])
            or "reference_confirmations" in data and not isinstance(data["reference_confirmations"], list)):
        raise ValueError("请在当前事项读取引用版本，并同时提交引用列表")
    return {k: data[k] for k in FIELDS if k in data}


def _prefix(topic, week):
    meeting_agenda.opinion_key(topic, week)
    return f"{PREFIX}{topic}:{week}:"


def _scope(topic, week, number, subject, primary):
    return dict(topic_id=topic, week=week, number=number, subject=subject, primary=primary)


def _records(conn, topic, week):
    prefix = _prefix(topic, week)
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key", (prefix + "*",)):
        row = json.loads(raw)
        ident = row.pop("id")
        if (checksum(row) != ident or row["topic_id"] != topic or row["week"] != week
                or key != prefix + str(row["sequence"]).zfill(12)
                or row["username"] not in mcp_access.MEMBERS):
            raise ValueError("引用记录与原评审不一致")
        yield dict(row, id=ident)


def _matching(rows, scope):
    return {row["username"]: row for row in rows if all(row[k] == v for k, v in scope.items())}


def _context(scope, member, previous):
    return checksum(["review-reference-v1", scope, member, previous.get("id")])


def _primary(conn, topic, week, info):
    if info.get("bucket") != "in_progress":
        return info["bucket"]
    execution = execution_context.describe(conn, topic, week)
    return review_thread.primary(info, execution.get("request_floor"), execution.get("scene"))


def save(conn, topic, week, actor, info, subject, opinion, change):
    """Called under the same lock as the guarded submission, before the current opinion is replaced."""
    if actor not in mcp_access.MEMBERS or not info.get("number"):
        if change is not None:
            raise ReviewConflict("当前身份或评审轮次不可用，请刷新")
        return
    records = list(_records(conn, topic, week))
    if change is None and not records:
        return
    main = subject is None
    if main:
        subject = _primary(conn, topic, week, info)
    scope = _scope(topic, week, info["number"], subject, main)
    previous = _matching(records, scope).get(actor, {})
    if change is None:
        if not previous:
            return
        refs, confirmations = previous["references"], previous["confirmed"]
    else:
        if change["reference_context"] != _context(scope, actor, previous):
            raise ReviewConflict("引用对应的身份、轮次、事项或意见已变化，请保留输入并重新核对")
        confirmations = change.get("reference_confirmations")
        refs = reference_text.validate(conn, topic, change["references"], confirmed=confirmations)
        if not refs and not previous:
            return
        if confirmations is None:
            confirmations = [None] * len(refs)
        if any(ack and ref not in previous.get("references", ()) for ref, ack in zip(refs, confirmations)):
            raise ReviewConflict("首次引用请选择当前版本，旧版仅可保留本人在该事项已保存的选段")
    sequence = records[-1]["sequence"] + 1 if records else 1
    record = dict(**scope, sequence=sequence, username=actor, updated_at=opinion["updated_at"],
                  opinion_version=checksum(opinion), previous=previous.get("id"),
                  references=refs, confirmed=confirmations)
    record["id"] = checksum(record)
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?)",
                 (_prefix(topic, week) + str(sequence).zfill(12), json.dumps(record, sort_keys=True)))


def primary(conn, topic, week, member, info, data):
    """Require the exact primary version, even for a first submission or live meeting."""
    if data is None:
        return
    if (type(data.get("number")) is not int or data["number"] != info.get("number")
            or not isinstance(data.get("material"), str)):
        raise ReviewConflict("引用需同时核对本人的材料版本和评审轮次")
    items = meeting_agenda.opinion_items(agenda_rounds.effective(conn, topic, week))
    if data["material"] != review_calendar.opinion_material(info, topic, week, member, items):
        raise ReviewConflict("材料或本人意见已变化，请重新核对")


def _summary(row):
    return {k: row[k] for k in ("id", "username", "number", "subject", "primary",
                               "updated_at", "opinion_version")}


def _display(conn, topic, row, cache):
    refs = reference_text.render(conn, topic, row["references"], cache=cache)
    for i, item in enumerate(refs):
        if item["status"] == "unavailable":
            continue
        group = payment_guard.round_id(topic)
        target = evidence_links.Target(group, group, row["week"], str(row["number"]), row["subject"],
                                       material=f"{item['start']}:{item['end']}", opinion=row["id"])
        ref = evidence_links.Reference(topic, item["floor"], str(item["post_id"]), item["revision"])
        item["relationship_id"] = evidence_links.key(target, ref, "citation")
        if item["status"] == "changed":
            item["confirmed"] = row["confirmed"][i] == item["current_revision"]
    pending = any(item["status"] == "unavailable" or item.get("confirmed") is False for item in refs)
    return dict(_summary(row), references=refs, needs_confirmation=pending)


def view(conn, topic, args, member, evidence, primary):
    """Only the committee thread endpoint calls this, inside its visibility snapshot."""
    if member not in mcp_access.MEMBERS:
        raise PermissionError
    week, number, subject = args["week"], evidence["round_number"], evidence["resolved_subject"]
    scope = _scope(topic, week, number, subject, primary)
    records = list(_records(conn, topic, week))
    current = _matching(records, scope)
    versions = {row["id"] for row in current.values()}
    # A merged or promoted matter no longer has a selectable independent
    # endpoint. Its source history stays reachable, never as a current vote.
    siblings = {subject}
    if records:
        state = review_matters._read(conn, week, topic)
        siblings.update(key for key, data in state["subjects"].items() if data.get("merged_into") == subject)
    history = [row for row in reversed(records) if row["id"] not in versions and
               (row["subject"] in siblings or primary and row["primary"])]
    cache = {}
    result = dict(reference_capabilities=dict(schema="spark.review.references.v1",
                                              max_items=reference_text.MAX_REFERENCES,
                                              max_length=reference_text.MAX_LENGTH, offsets="unicode_code_points"),
                  reference_context=_context(scope, member, current.get(member, {})) if number else None,
                  reference_reviews=[_display(conn, topic, row, cache) for row in current.values()],
                  reference_history=[_summary(row) for row in history])
    if "reference_revision" in args:
        prior = next((row for row in history if row["id"] == args["reference_revision"]), None)
        if prior is None:
            raise LookupError
        result["reference_record"] = _display(conn, topic, prior, cache)
    return result
