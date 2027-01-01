"""Compare one member's actual earlier ballot with the current visible Talk
archive. Neither endpoint establishes that anything was read or adopted.
"""
from . import (agenda_rounds, forum_intake, meeting_agenda, mcp_access, project_lifecycle,
               review_calendar as calendar, review_matters, review_reconcile, review_thread)
from .storage import checksum


def _main(conn, topic, week, info, member, subject, history):
    # Use the physical row, not a projection that can include another week's
    # opinion. merge() applies the round's cutoff and inherited-note overlay.
    rows = conn.execute("""SELECT username,decision,updated_at FROM meeting_opinions
                           WHERE topic_id=? AND week=? AND username=?""", (topic, week, member))
    item = next((r for r in agenda_rounds.merge(info, rows) if r["username"] == member), None)
    if not item:
        return None, None
    basis = info.get("opinion_bases", {}).get(member, {})
    origin = item.get("origin_week") or basis.get("origin_week")
    if origin:
        # Only the original seat may supply a comparison, even if the member
        # has since added a local note to the inherited decision.
        return None, origin if info.get("parent") == calendar.earlier(week) else None
    floor = basis.get("request_floor") or basis.get("floor")
    if (item.get("submitted_week", week) != week or
            review_thread.primary(info, floor, item.get("review_scene")) != subject):
        return None, None
    at = basis.get("decision_at") or item["updated_at"]
    forum_intake._time(at)
    history.append(dict(week=week, floor=int(floor) if floor else None, at=at))
    if not item.get("decision") or not basis.get("version"):
        return None, None
    # A manifest has no round number. Do not bind it by a timestamp shared
    # with the same member in an earlier archived round.
    if any(r["username"] == member and (r.get("decision_at") or r["updated_at"]) == at
           for prior in info.get("past", ()) for r in prior["items"]):
        return None, None
    return at, None


def _independent(saved, week, member, history):
    own = [row for row in saved.get("revisions", ()) if row["username"] == member]
    if not own:
        return None, saved.get("origin_week")
    last = own[-1]
    at = last.get("decision_at") or last["updated_at"]
    forum_intake._time(at)
    history.append(dict(week=week, floor=saved["floor"], at=at))
    if not last.get("decision") or last.get("origin_week") or not last.get("digest"):
        return None, None
    # Withdrawing must not resurrect an earlier vote. A note-only revision
    # retains the original digest and time but cannot be the source itself.
    original = [r for r in own if not r.get("decision_at")]
    if (not original or original[-1]["updated_at"] != at or
            original[-1]["decision"] != last["decision"] or original[-1]["digest"] != last["digest"]
            or sum(r["updated_at"] == at for r in original) != 1):
        return None, None
    return at, None


def _previous(conn, topic, requested, member, personal, history):
    subject = personal["subject"]
    week = requested
    bucket = agenda_rounds.read(conn, topic, week).get("bucket")
    # The calendar can join primary seats during a supplement period. The
    # independent ledger retains its own week and explicit handoff pointers.
    pairs = review_reconcile.links(conn) if personal["primary"] else {}
    origin = None
    while bucket:
        info = agenda_rounds.read(conn, topic, week)
        if (info.get("bucket") != bucket or (week, topic) in pairs
                or agenda_rounds.publications(conn, topic, week)):
            break
        subjects = review_matters._read(conn, week, topic)["subjects"] if bucket == "in_progress" else {}
        saved = subjects.get(subject, {})
        if saved.get("merged_into") or any(s.get("merged_into") == subject for s in subjects.values()):
            break
        earlier = calendar.earlier(week)
        if not personal["primary"]:
            if not saved or f"{saved['floor']}/{saved['kind']}" != subject:
                break
            if week == requested and saved.get("origin_week") != earlier:
                break  # Identical floor and kind alone do not establish continuity.
        if week != requested:
            if personal["primary"]:
                if saved.get("revisions"):
                    break  # same key also used as an independent matter
                at, prior = _main(conn, topic, week, info, member, subject, history)
            else:
                at, prior = _independent(saved, week, member, history)
                if not at and prior != earlier:
                    break
            if at:
                if origin and week != origin:
                    break
                return week, at
            if not prior or prior >= week or origin and origin < prior:
                break
            origin = prior
        week = earlier
    return None


def _diff(conn, topic, versions, rows):
    changes = dict(added=[], edited=[], unavailable=[])
    for floor in sorted(set(rows) | set(map(int, versions))):
        row = rows.get(floor)
        old = versions.get(str(floor))
        if not row or row["restricted"] or (str(floor) in versions and not old):
            changes["unavailable"].append(floor)
        elif not old:
            changes["added"].append(floor)
        elif old != row["revision"]:
            # A manifest proves an observed hash, not availability of its
            # underlying revision. Do not substitute today's text.
            post = calendar.get(conn, f"forum_prior:{topic}:{floor}:{old}").get("post")
            if (not post or post.get("restricted", True) or post.get("post_id") != row["post_id"]
                    or post.get("revision") != old):
                return None
            project_lifecycle._check_post(post)
            changes["edited"].append(floor)
    return changes


def build(conn, topic, week, member, personal, rows, current):
    """Return only the caller's own coordinates, never comment text or votes."""
    if member not in mcp_access.MEMBERS:
        raise PermissionError
    subject = personal["subject"]
    result = dict(available=False, subject=subject, history=[])
    try:
        prior = _previous(conn, topic, week, member, personal, result["history"])
        if not prior or member not in meeting_agenda.VOTING_MEMBERS:
            return dict(result, reason="没有可核实的本人同一事项跨周表态，无法比较")
        if not current or not rows:
            return dict(result, reason="当前整帖资料不完整或已过期，无法比较")
        start, at = prior
        basis = calendar.get(conn, review_thread._basis_key(topic, start, member, subject))
        manifest = basis.get("manifest")
        if basis.get("at") != at or not review_thread.HASH.fullmatch(manifest or ""):
            return dict(result, reason="原表态未绑定可靠的整帖版本，无法比较")
        versions = calendar.get(conn, "review_thread_versions:" + manifest)
        if (not versions or checksum([topic, versions]) != manifest or "1" not in versions or
                any(not review_thread.NUMBER.fullmatch(n) or
                    v is not None and not review_thread.HASH.fullmatch(v) for n, v in versions.items())):
            return dict(result, reason="历史版本清单不完整，无法比较")
        changes = _diff(conn, topic, versions, rows)
        if changes is None:
            return dict(result, reason="历史修订无法核对，无法比较")
        latest = {str(n): None if p["restricted"] else p["revision"] for n, p in rows.items()}
        return dict(result, available=True, start=dict(week=start, version=manifest),
                    end=dict(week=week, version=checksum([topic, latest])), **changes)
    except (LookupError, AttributeError, TypeError, ValueError, OverflowError):
        # A corrupt optional history must not disable the ordinary reader.
        return dict(result, reason="历史表态或归档无法核对，无法比较")
