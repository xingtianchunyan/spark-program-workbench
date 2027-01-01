"""Read-only comparison of stored review relationships. No votes or publication.

Agenda material, an independent matter's impact digest and a Talk revision
are different namespaces. A missing link stays missing on a newer capture.
Only opaque checksums, never free text or account identifiers, leave this module.
"""
import json

from . import (agenda_rounds, lifecycle_reviews, review_calendar, review_materials,
               review_matters, review_thread)
from .storage import checksum


def common(row):
    """Compare relationships separately from the physical-row digest inventory.

    The prior lifecycle view does not expose raw opinion hashes. T39 also
    checks every original table independently, including notes and metadata.
    """
    keys = ("topic_id", "kind", "week", "at", "floor", "review_round", "matter_kind",
            "material_version", "historical", "detected", "related", "status")
    return {key: row[key] for key in keys if key in row}


def _topics(topics):
    for topic in sorted(set(map(str, topics))):
        if not review_thread.NUMBER.fullmatch(topic):
            raise ValueError("评审主题编号无效")
        yield topic


def _id(topic, kind, *parts):
    return f"reviews/{topic}/{kind}/" + checksum(parts)[:24]


def _status(row, changed):
    if row.get("detected"):
        return "待核实"
    if row["kind"] == "opinion" and not row.get("material_version"):
        return "资料缺失"
    if changed:
        return "待核实"
    if row["kind"] == "opinion" and not row.get("related"):
        return "部分核实"
    return "已核实"


def _available(conn, topic, week, member, subject, at):
    # A single last manifest is stored per member/subject. Never attach
    # a newer one to an older opinion or guess a basis for a note-only edit.
    basis = review_calendar.get(conn, review_thread._basis_key(topic, week, member, subject))
    key = basis.get("manifest", "")
    if basis.get("at") != at or not review_thread.HASH.fullmatch(str(key)):
        return None
    versions = review_calendar.get(conn, "review_thread_versions:" + key)
    return key if versions and checksum([topic, versions]) == key else None


def _primary(conn, topic, emit):
    physical = {(r["week"], r["username"], r["updated_at"]): dict(r)
                for r in conn.execute("SELECT * FROM meeting_opinions WHERE topic_id=?", (topic,))}
    for week, body in conn.execute("SELECT week,data FROM agenda_rounds WHERE topic_id=?", (topic,)):
        info = json.loads(body)
        active = agenda_rounds.effective(conn, topic, week)
        suspended = review_materials.suspended(conn, topic, week)
        for seat in [*info.get("past", []), info]:
            old = seat is not info
            n = str(seat["number"])
            rid = emit("round", [week, n], seat, week, seat.get("ended" if old else "since"),
                       floor=seat.get("floor"), number=n, historical=old)
            for item in seat.get("items", []) if old else active:
                origin = item.get("origin_week") or item.get("submitted_week") or week
                if origin != week:
                    continue
                name, at = item["username"], item["updated_at"]
                source = physical.pop((week, name, at), None)
                basis = seat.get("opinion_bases", {}).get(name) or {}
                floor = basis.get("request_floor") or basis.get("floor")
                manifest = None
                if item.get("decision") and basis:
                    subject = review_thread.primary(seat, floor, item.get("review_scene"))
                    manifest = _available(conn, topic, week, name, subject, at)
                emit("opinion", [week, n, name, at], [source, item, basis], week, at,
                     floor=floor, number=n, historical=old, related=[rid], manifest=manifest,
                     version=basis.get("version"), changed=not old and suspended)
    # Retain original submissions even where a cross-week link, correction or
    # missing agenda leaves no unambiguous seat. Never infer from a later round.
    for (week, name, at), item in physical.items():
        emit("opinion", [week, "", name, at], item, week, at, historical=True)


def _matters(conn, topic, emit):
    issued = {}
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key",
                                 (review_matters.PREFIX + "????-??-??:" + topic,)):
        week, state = key.split(":")[1], json.loads(raw)
        floors = review_matters._evidence(conn, topic, agenda_rounds.read(conn, topic, week))
        subjects = state["subjects"]
        for sid, subject in subjects.items():
            floor, kind = subject["floor"], subject["kind"]
            if kind not in review_matters.KINDS or sid != f"{floor}/{kind}" or not lifecycle_reviews._number(floor):
                raise ValueError("评审事项与楼层不一致")
            origin = subject.get("origin_week")
            parent = issued.get((origin, sid))
            merged = bool(subject.get("merged_into"))
            mid = emit("matter", [week, sid], subject, week, subject.get("created_at"),
                       floor=floor, matter_kind=kind, historical=merged, related=[parent],
                       changed=bool(origin and not parent))
            issued[week, sid] = mid
            digest = (state["closed_digests"].get(sid) if "closed_digests" in state else
                      review_matters._digest(conn, topic, week, subject, floors))
            revisions = subject["revisions"]
            last = {rev["username"]: i for i, rev in enumerate(revisions)}
            for i, rev in enumerate(revisions):
                name, at = rev["username"], rev["updated_at"]
                old = merged or i != last[name]
                manifest = _available(conn, topic, week, name, sid, at) if rev.get("decision") else None
                emit("opinion", [week, sid, i], rev, week, at, floor=floor, matter_kind=kind,
                     related=[mid], historical=old, version=rev.get("digest"), manifest=manifest,
                     changed=not old and (not digest or rev.get("digest") != digest))
        for sid, subject in subjects.items():
            target = subject.get("merged_into")
            if target:
                emit("merge", [week, sid, target], subject, week, subject.get("merged_at"),
                     floor=subject["floor"], related=[issued[week, sid], issued.get((week, target))],
                     changed=target not in subjects)
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ?",
                                 (f"execution_snapshot:{topic}:????-??-??",)):
        week, snapshot = key.split(":")[-1], json.loads(raw)
        for detected in review_matters._detected(snapshot):
            sid = detected["id"]
            if (week, sid) not in issued and lifecycle_reviews._number(detected["floor"]):
                issued[week, sid] = emit("matter", [week, sid], [snapshot, sid], week, "",
                                         floor=detected["floor"], matter_kind=detected["kind"], detected=True)


def project(conn, topics):
    """Index source rows independently of what the existing timeline displays."""
    rows = {}

    def emit(kind, parts, raw, week, at, *, floor=None, number="", related=(),
             changed=False, version="", manifest=None, **extra):
        uid = _id(topic, kind, *parts)
        if uid in rows or not lifecycle_reviews._date(week):
            raise ValueError("评审记录重号或评审期无效")
        row = dict(topic_id=topic, kind=kind, week=week, at=lifecycle_reviews._date(at),
                   related=list(dict.fromkeys(r for r in related if r)), source_digest=checksum(raw), **extra)
        if lifecycle_reviews._number(floor):
            row["floor"] = int(floor)
        if lifecycle_reviews._number(number):
            row["review_round"] = number
        if isinstance(version, str) and review_thread.HASH.fullmatch(version):
            row["material_version"] = version
            row["version_kind"] = "matter" if row.get("matter_kind") else "agenda"
        row["status"] = _status(row, changed)
        if manifest:
            row["available_manifest"] = manifest
        rows[uid] = row
        return uid

    for topic in _topics(topics):
        _primary(conn, topic, emit)
        _matters(conn, topic, emit)
    return rows


def legacy(conn, topics):
    """Independent baseline from the unmodified lifecycle event projector."""
    rows = {}
    for topic in _topics(topics):
        history = lifecycle_reviews._History(conn, topic)
        history.primary()
        history.matters()
        for uid, event in history.rows.items():
            row = common(event)
            row["topic_id"] = topic
            if "round" in event:
                row["review_round"] = event["round"]
            row["status"] = _status(row, bool(event.get("warning")))
            rows[uid] = row
    return rows
