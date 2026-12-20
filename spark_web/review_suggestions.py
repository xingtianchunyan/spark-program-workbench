"""Apply one suggestion to an exact selection in a live review round."""

from __future__ import annotations

import json

from . import comment_rewrite, legacy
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
    if kind not in ("replace", "rewrite") or type(manual) is not bool:
        raise ValueError("请选择直接替换或按说明改写。")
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
    # A manual edit or re-selection can change the preview. Never splice a client-supplied
    # replacement or reuse a confirmation for a different amount.
    change = comment_rewrite.usd_change(doc, target)
    if change:
        if not manual or not target["can_confirm_usd"]:
            raise PermissionError("仅联络员可以核对并确认金额。")
        if kind != "replace":
            raise ValueError("修改金额请使用直接替换，并由联络员核对后确认。")
        if data.get("usd_confirmation") != change:
            raise ConfirmAmount(change)
    elif "usd_confirmation" in data:
        raise ReviewConflict("选段或金额已变化，请重新核对批注。")
    return target, kind, manual, change


def apply(store, session, data, *, context, authenticate):
    """Never hold a write lock while waiting for AI. Recheck the full snapshot before saving."""
    draft_id = data.get("id")
    if type(draft_id) is not int or type(data.get("comment_id")) is not int:
        raise ValueError("请选择有效的草稿和批注。")
    actor = session["username"]
    doc = context(store.review_document(draft_id, actor), session)
    target, kind, manual, change = _prepare(doc, data)
    if change:
        replacement = change["replacement"]
    else:
        replacement = target["body"] if kind == "replace" else comment_rewrite.rewrite(doc, target)
    replacement = comment_rewrite.validate_replacement(doc, target, replacement, confirmed_usd=bool(change))
    start, end = target["start_offset"], target["end_offset"]
    text = doc["draft_content"][:start] + replacement + doc["draft_content"][end:]
    shift = len(replacement) - (end - start)
    with store.transaction() as conn:
        renewed = authenticate()
        if not renewed or any(renewed.get(k) != session.get(k) for k in ("username", "role", "forum_username")):
            raise PermissionError("登录状态或权限已变更，请重新登录。")
        current = context(store._review_document(conn, draft_id, actor), renewed, connection=conn)
        _prepare(current, data)
        now = utcnow()
        store._save_review_text(conn, draft_id, text, now, actor)
        store._keep_legacy_acceptance(conn, draft_id, [target["id"], *target["overlap_ids"]])
        # Offsets refer to the visible pre-edit text, including on pre-cleanup legacy drafts.
        # Splice by known coordinates even if the same phrase occurs elsewhere.
        for c in current["comments"]:
            if c["deleted_at"]:
                continue
            left, right = c["start_offset"], c["end_offset"]
            if left is not None:
                if left >= end:
                    left, right = left + shift, right + shift
                elif right > start:
                    left = right = None
            conn.execute("UPDATE review_draft_comments SET start_offset=?,end_offset=? WHERE id=?",
                         (left, right, c["id"]))
        conn.execute("""UPDATE review_draft_comments SET disposition='已采纳', handled_at=?, handled_by=?,
                     applied_text=?, applied_quote=?, applied_kind=?, applied_instruction=?, applied_manually=?
                     WHERE draft_id=? AND id=?""",
                     (now, actor, replacement, target["quote"], kind, target["body"], manual, draft_id, target["id"]))
        conn.executemany("""UPDATE review_draft_comments SET disposition='已被替代', superseded_by=?,
                         handled_by=?, handled_at=? WHERE draft_id=? AND id=?""",
                         [(target["id"], actor, now, draft_id, i) for i in target["overlap_ids"]])
        result = store._review_document(conn, draft_id, actor)
        details = dict(comment_id=target["id"], kind=kind, manual=manual,
                       legacy_accepted=target["legacy_accepted"], usd_confirmed=bool(change),
                       superseded=target["overlap_ids"], before=doc["revision"], after=result["revision"])
        conn.execute("""INSERT INTO audit_events(actor,action,target,details_json,created_at)
                     VALUES(?, 'review_comment_applied', ?, ?, ?)""",
                     (actor, str(draft_id), json.dumps(details), now))
    return context(result, session)
