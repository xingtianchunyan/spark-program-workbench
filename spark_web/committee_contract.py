"""Opt-in, read-only UI contract. Never forward arbitrary storage/session fields.

The business modules select the agenda, request, ledger and draft status. This
module owns wire types and visibility, never classification or authorization.
"""
from __future__ import annotations

import re

from . import meeting_agenda

VERSION = "v1"
LIAISON = "xingtianchunyan"
GROUPS = ("vote", "review", "waiting", "followup", "reviewed")
DRAFT_FILTERS = ("pending", "reviewed", "published")


def _positive(value):
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,14}", str(value)) else None


def _text(value):
    return value if isinstance(value, str) else ""


def _fields(row, keys):
    return {k: _text(row.get(k)) for k in keys}


def _identity(member):
    return dict(contract=VERSION, member=member,
                can_vote=member in meeting_agenda.VOTING_MEMBERS, is_liaison=member == LIAISON)


def review_state(action):
    if not action:
        return "pending"
    return "expired" if action.get("automatic") else action["decision"]


def scan(member, status):
    return dict(**_identity(member), scan={key: status[key] for key in (
        "running", "has_snapshot", "snapshot_at", "last_source", "last_status", "snapshot_updated",
        "last_full_at", "last_full_status", "last_full_snapshot_updated",
        "schedule_reason", "next_eligible_at", "client_online")})


def tasks(panel):
    member = panel["member"]
    return dict(**_identity(member), week=panel["week"],
                tasks={key: [_task(row, member == LIAISON) for row in panel["tasks"][key]]
                       for key in GROUPS})


def _task_focus(focus):
    # Explicit allowlist. Never pass an execution context or a raw forum row.
    matters = []
    for m in focus.get("matters", ()):
        if m.get("kind") not in ("payment", "review", "question", "change") or m.get(
                "status") not in ("open", "waiting", "acknowledged"):
            continue
        floors = {key: _positive(m.get(key)) for key in
                  ("floor", "origin_floor", "review_reply_floor", "funding_reply_floor")}
        matters.append(dict(kind=m["kind"], status=m["status"], **floors,
                            excerpt=_text(m.get("excerpt")) if floors["floor"] else ""))
    floor = _positive(focus.get("floor"))
    return dict(code=_text(focus.get("code")), stale=bool(focus.get("stale")), floor=floor,
                excerpt=_text(focus.get("excerpt")) if floor else "", matters=matters)


def _task(row, liaison):
    result = dict(topic_id=str(row["topic_id"]), **_fields(row, ("title", "week", "kind", "status", "next")))
    if row["kind"] == "vote":
        result.update(round_number=_positive(row["number"]), vote_state=row["vote_state"],
                      inherited=row["inherited"], followup_deferred=row["followup_deferred"],
                      material_week=row.get("material_week") or row["week"],
                      continuation=_text(row.get("continuation")), focus=_task_focus(row.get("focus", {})))
        target = dict(type="project", topic_id=result["topic_id"], week=result["week"],
                      round_number=result["round_number"])
        if liaison:
            kind = row.get("followup_kind")
            result.update(comment_only=[v for v in row.get("comment_only", ()) if v in row["missing"]],
                          followup_kind=kind, meeting_deferred=bool(row.get("meeting_deferred")),
                          minutes_reason=_text(row.get("minutes_reason")))
            if kind in ("minutes", "both"):
                target.update(type="minutes", key=row["minutes_key"])
        result["target"] = target
    else:
        result.update(target=dict(type="draft", topic_id=result["topic_id"], draft_id=row["draft_id"]),
                      review_round_number=row["review_round_number"],
                      draft_id=row["draft_id"], reply_number=_positive(row["number"]),
                      review_state=row["review_state"], wording_approved=row["wording_approved"])
        if liaison:
            result["automatic"] = list(row["automatic"])
    if liaison:
        result["missing"] = list(row["missing"])
    return result


def drafts(member, rows, status):
    def summary(row):
        return dict(draft_id=row["id"], topic_id=str(row["topic_id"]), title=_text(row.get("title")),
                    reply_week=row.get("reply_week") or None, reply_number=_positive(row.get("reply_number")),
                    review_round_number=row["review_round_number"],
                    viewer_status=row["viewer_status"], review_state=review_state(row.get("my_review")),
                    wording_approved=bool(row.get("my_approval")), review_due_at=row["review_due_at"],
                    publish_on=row.get("publish_on") or None, publish_due=row["publish_due"],
                    published_floor=_positive(row.get("published_floor")))
    return dict(**_identity(member), status=status, drafts=[summary(row) for row in rows])


def _matter(row):
    fields = _fields(row, ("kind", "summary", "status", "scene", "resolution"))
    for name in ("floor", "origin_floor", "reply_floor", "payment_floor",
                 "review_reply_floor", "funding_reply_floor"):
        fields[name] = _positive(row.get(name))
    matters = row.get("matters") if isinstance(row.get("matters"), dict) else {}
    fields["matters"] = {key: value for key, value in matters.items()
                         if key in {"review", "payment", "change", "question"}
                         and isinstance(value, str) and value in {"open", "waiting", "acknowledged", "handled"}}
    return fields


def _execution(ctx):
    if not ctx:
        return None
    floor = _positive(ctx.get("request_floor"))
    # request_summary may aggregate several posts. Never bind it to one floor.
    primary = next((r for r in ctx.get("review_items") or () if floor and _positive(r.get("floor")) == floor), {})
    return dict(**_fields(ctx, ("scene", "suggested_scene", "reason", "warning")),
                manual=bool(ctx.get("manual")), needs_reply=bool(ctx.get("needs_reply")),
                waiting=bool(ctx.get("waiting")), payment_requested=bool(ctx.get("payment_requested")),
                request_floor=floor,
                request_hash=(_text(ctx.get("request_hash")) or None) if floor else None,
                primary_summary=_text(ctx.get("primary_summary") or primary.get("summary")) if floor else "",
                review_items=[_matter(r) for r in ctx.get("review_items") or ()])


def funding(ledger):
    """Post-round, display-only. Blank is unknown. No float conversion or recomputation."""
    if ledger is None:
        return None
    incomplete = bool(ledger["incomplete"])

    def amount(value):
        return value if not incomplete and isinstance(value, str) and re.fullmatch(
            r"[0-9]+(?:\.[0-9]+)?", value) else None

    fields = {key: amount(ledger.get(key)) for key in
              ("grant_usd", "grant_ckb", "paid_ckb", "reserved_ckb", "available_ckb", "approved_ckb")}
    proofs = [] if incomplete else [
        dict(tx=p["tx"], amount_ckb=amount(p["amount"])) for p in ledger.get("proofs") or ()
        if amount(p.get("amount")) is not None and re.fullmatch(r"0x[0-9a-fA-F]{64}", _text(p.get("tx")))]
    return dict(**fields, incomplete=incomplete, proofs=proofs, warning=_text(ledger.get("warning")))


def detail(card):
    focus = card["focus"]

    def rows(key):
        return [dict(**_fields(row, ("key", "label", "value")), floor=_positive(row.get("floor")))
                for row in focus[key]]

    def opinion(row):
        return _fields(row, ("username", "decision", "note", "budget", "budget_basis",
                             "review_scene", "origin_week", "counted_as", "updated_at"))

    return dict(**_identity(card["member"]),
                **_fields(card, ("topic_id", "title", "week", "bucket", "author", "body",
                                 "update", "summary", "warning")),
                material_week=card.get("material_week") or card["week"],
                round_number=_positive(card.get("round_number")), floor=_positive(card.get("floor")),
                archived=bool(card["archived"]), closed=bool(card["closed"]),
                focus=dict(**_fields(focus, ("code", "scene", "warning")), stale=bool(focus.get("stale")),
                           items=rows("items"), funds=rows("funds")),
                execution=_execution(card.get("execution")), funds=card["funds"],
                opinions=[opinion(r) for r in card["opinions"]],
                history=[_fields(r, ("week", "outcome", "text")) for r in card["history"]])
