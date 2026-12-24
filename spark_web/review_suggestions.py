"""Apply one suggestion to an exact selection in a live review round."""

from __future__ import annotations

import json

from . import comment_rewrite, decision_guard, legacy
from .storage import ReviewConflict, comment_body, utcnow


class ConfirmAmount(ReviewConflict):
    def __init__(self, change):
        super().__init__("请核对金额并勾选确认。本次仅修改草稿，原始决议保持不变。")
        self.change = change


def _identity(name):
    return (name or "").strip().removeprefix("@").casefold()


def _open(note):
    # Prior to 2.24.0, “已采纳” recorded agreement but never wrote the draft.
    return (not note["deleted_at"] and note["applied_text"] is None and note["superseded_by"] is None
            and note["disposition"] not in ("不采纳", "已被替代"))


def _attached(text, note):
    start, end = note["start_offset"], note["end_offset"]
    return (type(start) is int and type(end) is int and 0 <= start < end <= len(text)
            and text[start:end] == note["quote"] and bool(note["quote"].strip()))


def _overlaps(notes, target):
    return [c["id"] for c in notes if c["id"] != target["id"] and _open(c)
            and c["start_offset"] is not None and c["end_offset"] is not None
            and c["start_offset"] < target["end_offset"] and c["end_offset"] > target["start_offset"]]


def decorate(doc, session, members, *, local=False):
    """Capabilities are computed on the server, never accepted from the client."""
    actor, member = session["username"], _identity(session.get("forum_username"))
    liaison = member == "xingtianchunyan" or (local and actor == "local-admin")
    manual = liaison or session["role"] == "administrator"
    notes = doc["comments"]
    doc["protected_ranges"] = comment_rewrite.protected_ranges(doc)
    for c in notes:
        if not _attached(doc["draft_content"], c):
            c["start_offset"] = c["end_offset"] = None
    for c in notes:
        live = not doc["published_post_id"] and _open(c)
        overlaps = _overlaps(notes, c) if live and c["start_offset"] is not None else []
        author = _identity(members.get(c["author"]) or c["author"])
        other = member in legacy.COMMITTEE_MEMBERS and actor != c["author"] and member != author
        legacy_accepted = _open(c) and c["disposition"] == "已采纳"
        attached = c["start_offset"] is not None
        change = comment_rewrite.usd_change(doc, c) if live and attached else None
        c.update(legacy_accepted=legacy_accepted, usd_change=change, can_confirm_usd=live and liaison,
                 overlap_ids=overlaps, can_manual=live and manual and (not change or liaison),
                 can_adopt=live and other and attached and not (overlaps or legacy_accepted or change))


def _prepare(doc, data):
    if (doc["published_post_id"] or data.get("revision") != doc["revision"]
            or data.get("round_token") != doc["round_token"]):
        raise ReviewConflict("草稿、批注或审阅状态已变化，请重新打开草稿后再处理。")
    if data.get("decision_stamp") != doc["decision_stamp"]:
        raise ReviewConflict("决议有更新，请刷新核对。")
    target = next((dict(c) for c in doc["comments"] if c["id"] == data["comment_id"]), None)
    if not target or not _open(target):
        raise ReviewConflict("批注已处理或已删除，请刷新后核对。")
    kind, manual = data.get("kind"), data.get("manual", False)
    position = data.get("position", "replace")
    if kind not in ("replace", "rewrite") or type(manual) is not bool:
        raise ValueError("请选择直接替换或按说明改写。")
    if position != "replace" and not manual:
        raise PermissionError("仅联络员或管理员可手动选择补充位置或等义措辞。")
    if position == "wording" and kind != "replace":
        raise ValueError("请直接使用已核对的结项措辞。")
    detached = target["start_offset"] is None
    if manual:
        if not target["can_manual"]:
            raise PermissionError("仅联络员或管理员可以手动处理。")
        target["body"] = comment_body(data.get("body", target["body"]), kind)
    else:
        if target["legacy_accepted"]:
            raise ReviewConflict("旧版批注只记录了采纳，请由联络员手动应用。")
        if target["usd_change"]:
            raise PermissionError("仅联络员可以核对并确认金额。")
        if detached:
            raise ReviewConflict("原文已变化，请由联络员重新选择位置。")
        if target["overlap_ids"]:
            raise ReviewConflict("选区有多条批注，请由联络员手动选择。")
        if not target["can_adopt"]:
            raise PermissionError("不能采纳自己的批注，请由另一名委员采纳。")
        if target["kind"] not in ("note", kind) or "body" in data:
            raise ValueError("采纳时不能改动他人的批注或替换方式。")
    if detached:
        target.update(start_offset=data.get("start"), end_offset=data.get("end"), quote=data.get("quote"))
        if not _attached(doc["draft_content"], target):
            raise ReviewConflict("请在当前正文中重新选择准确的替换位置。")
        target["overlap_ids"] = _overlaps(doc["comments"], target)
    elif any(key in data for key in ("start", "end", "quote")):
        raise ValueError("请按原批注的选区处理。")
    comment_rewrite.check_position(doc, target, position)
    if "repair_wording" in data:
        spans = comment_rewrite.protected_selection(doc, target)
        if (position not in ("before", "after") or not manual or len(spans) != 1
                or not spans[0].get("needs_repair") or not data["repair_wording"]):
            raise ValueError("请重新核对原决议和补正要求。")
        comment_rewrite.check_position(doc, dict(target, body=data["repair_wording"]), "wording")
    elif position in ("before", "after"):
        # No selected text is replaced, so overlapping notes remain actionable.
        target["overlap_ids"] = []
    # A manual edit or re-selection can change the preview. Never splice a client-supplied
    # replacement or reuse a confirmation for a different amount.
    change = comment_rewrite.usd_change(doc, target)
    if change:
        if position != "replace":
            raise ValueError("请单独核对金额，不能把金额变更作为理由插入。")
        if not manual or not target["can_confirm_usd"]:
            raise PermissionError("仅联络员可以核对并确认金额。")
        if kind != "replace":
            raise ValueError("修改金额请使用直接替换，并由联络员核对后确认。")
        if data.get("usd_confirmation") != change:
            raise ConfirmAmount(change)
    elif "usd_confirmation" in data:
        raise ReviewConflict("选段或金额已变化，请重新核对批注。")
    return target, kind, manual, change, position


def apply(store, session, data, *, context, authenticate):
    """Never hold a write lock while waiting for AI. Recheck the full snapshot before saving."""
    draft_id = data.get("id")
    if type(draft_id) is not int or type(data.get("comment_id")) is not int:
        raise ValueError("请选择有效的草稿和批注。")
    actor = session["username"]
    doc = context(store.review_document(draft_id, actor), session)
    target, kind, manual, change, position = _prepare(doc, data)
    start, end = target["start_offset"], target["end_offset"]
    revised = None
    edits = []
    repair = data.get("repair_wording")
    if repair:
        revised = comment_rewrite.approved_opening(doc, dict(target, body=repair))
        edits.append((start, end, repair))
    if position in ("before", "after"):
        start, replacement, applied = comment_rewrite.insert_paragraph(doc, target, position, ai=kind == "rewrite")
        end = start
    elif position == "wording":
        revised = comment_rewrite.approved_opening(doc, target)
        replacement = applied = target["body"]
    else:
        if change:
            replacement = change["replacement"]
        else:
            replacement = target["body"] if kind == "replace" else comment_rewrite.rewrite(doc, target)
        replacement = applied = comment_rewrite.validate_replacement(
            doc, target, replacement, confirmed_usd=bool(change))
    applied_kind = kind if position == "replace" else position + "-" + kind
    if repair:
        applied_kind = "corrected-" + applied_kind
    edits.append((start, end, replacement))
    # Both operations refer to pre-edit offsets. At the same starting point,
    # replace the opening first, then prepend the independent paragraph.
    edits.sort(reverse=True)
    text = doc["draft_content"]
    for start, end, part in edits:
        text = text[:start] + part + text[end:]
    if repair:
        if len(text) > 100_000:
            raise ValueError("补充后草稿超过 100,000 字符，请缩短正文。")
        decision_guard.validate_edit(doc, text, approved_wording=True)
    with store.transaction() as conn:
        renewed = authenticate()
        if not renewed or any(renewed.get(k) != session.get(k) for k in ("username", "role", "forum_username")):
            raise PermissionError("登录状态或权限已变更，请重新登录。")
        current = context(store._review_document(conn, draft_id, actor), renewed, connection=conn)
        _prepare(current, data)
        now = utcnow()
        if revised:
            store._save_review_decision(conn, draft_id, revised)
        store._save_review_text(conn, draft_id, text, now, actor)
        store._keep_legacy_acceptance(conn, draft_id, [target["id"], *target["overlap_ids"]])
        # Offsets refer to the visible pre-edit text, including on pre-cleanup legacy drafts.
        # Splice by known coordinates even if the same phrase occurs elsewhere.
        for c in current["comments"]:
            if c["deleted_at"]:
                continue
            left, right = c["start_offset"], c["end_offset"]
            for start, end, part in edits:
                if left is None:
                    break
                if left >= end:
                    shift = len(part) - (end - start)
                    left, right = left + shift, right + shift
                elif right > start:
                    left = right = None
            conn.execute("UPDATE review_draft_comments SET start_offset=?,end_offset=? WHERE id=?",
                         (left, right, c["id"]))
        conn.execute("""UPDATE review_draft_comments SET disposition='已采纳', handled_at=?, handled_by=?,
                     applied_text=?, applied_quote=?, applied_kind=?, applied_instruction=?, applied_manually=?
                     WHERE draft_id=? AND id=?""",
                     (now, actor, applied, target["quote"], applied_kind, target["body"], manual, draft_id, target["id"]))
        conn.executemany("""UPDATE review_draft_comments SET disposition='已被替代', superseded_by=?,
                         handled_by=?, handled_at=? WHERE draft_id=? AND id=?""",
                         [(target["id"], actor, now, draft_id, i) for i in target["overlap_ids"]])
        result = store._review_document(conn, draft_id, actor)
        details = dict(comment_id=target["id"], kind=kind, position=position, manual=manual,
                       corrected_opening=bool(repair),
                       legacy_accepted=target["legacy_accepted"], usd_confirmed=bool(change),
                       superseded=target["overlap_ids"], before=doc["revision"], after=result["revision"])
        conn.execute("""INSERT INTO audit_events(actor,action,target,details_json,created_at)
                     VALUES(?, 'review_comment_applied', ?, ?, ?)""",
                     (actor, str(draft_id), json.dumps(details), now))
    return context(result, session)
