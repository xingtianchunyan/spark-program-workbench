"""Read-only projection of applicant matters, replies and verified installment notices."""
from datetime import datetime
import re

from . import funding_evidence, funding_notices, payment_guard

_TERMINAL = {"通过并结项", "部分通过并结项", "关停项目", "关停并部分拨款", "关停且不再拨款", "完成", "关闭"}
_DECISIONS = {"待补充说明", "通过评审", "同意拨款", "通过评审 + 同意拨款", "回应问题", "待定论"}
_PRIORITY = {"final": 0, "milestone": 1, "progress": 2}
_PUBLIC = ("floor", "summary", "scene", "kind", "status", "reply_floor", "payment_floor", "origin_floor", "resolution")
_INSTALLMENTS = {"second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "midterm"}
_AMOUNT = re.compile(r"\d\s*(?:%|％|CKB|USD|美元)|(?:USD|CKB|\$)\s*\d", re.I)


def requested_part(text, *, post=""):
    # An event/weekly report number or an incidental mention of an earlier
    # installment cannot identify which request a transfer settled.
    matches = list(funding_notices._INSTALLMENT.finditer(text))
    if len(matches) != 1 or _AMOUNT.search(post or text):
        return ""
    match = matches[0]
    if match["cn"] and not re.match(r"(?:中期款|尾款|第.[期笔次]\s*(?:的)?(?:资金|款|付款|拨款|支付|发放|资助))",
                                    text[match.start():]):
        return ""
    return funding_notices.installment_name(match)


def payments(conn, topic, source, meetings):
    """Bind verified outputs to the complete observation, never to a running balance."""
    events = source.get("events", [])
    if source.get("incomplete") or not any("payment" in e.get("flags", []) for e in events):
        return {}
    try:
        evidence = funding_evidence.collect(topic)
        if evidence.errors:
            return {}
        posts = {e["floor"]: e for e in events if not e.get("applicant")}
        links = {}
        for tx, proof in evidence.verified.items():
            floor, part = proof["floor"], proof["part"]
            post = posts.get(floor)
            if not post or part not in _INSTALLMENTS:
                continue
            digest = evidence.notices[str(floor)].get("digest")
            if not digest or post.get("notice_digest") != digest:
                continue
            if not payment_guard.foreign_owner(conn, topic, tx, meetings=meetings):
                links[floor] = part
        return links
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        # The funding panel surfaces invalid evidence. Keep unresolved matters visible.
        return {}


def _predates(item, event):
    try:
        stamp = event.get("posted_at") or event.get("published_at")
        return datetime.fromisoformat(item["updated"].replace("Z", "+00:00")) <= datetime.fromisoformat(
            stamp.replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _payment(event, part, items, active):
    candidates = [r for r in items.values() if r.get("part") == part and r.get("payment_requested")]
    if len(candidates) != 1:
        return
    item = candidates[0]
    target = event.get("request_floor") or event.get("reply_to")
    if (target and str(target) != item["floor"] or item.get("revised") or not _predates(item, event)):
        return
    item["payment_floor"] = str(event["floor"])
    # A receipt answers a pure installment request. It cannot stand in for
    # a deliverable review, an outstanding question or a request for materials.
    if item["status"] in ("open", "acknowledged") and item.get("payment_only"):
        item.update(status="handled", resolution="已核实本期收款")
        active.pop(int(item["floor"]), None)


def _supplements(event, active, scene):
    if not event.get("supplement") and not event.get("explicit_material"):
        return None
    reply = event.get("reply_to")
    waiting = [r for r in active.values() if r["status"] == "waiting"
               and (not reply or str(reply) in (r.get("reply_floor"), r["floor"]))]
    if len(waiting) != 1:
        return None
    prior = waiting[0]
    if scene not in ("progress", prior["scene"]):
        return None
    if not reply and not event.get("explicit_material") and (
            event.get("progress") or event.get("flags") or event.get("legacy_reference")):
        return None
    return prior


def _applicant(event, items, active):
    floor = event["floor"]
    flags = set(event.get("flags", ()))
    scene = "final" if "final" in flags else "milestone" if flags & {"review", "payment"} else "progress"
    prior = _supplements(event, active, scene)
    summary = event.get("summary", "")
    if not flags and not prior:
        if event.get("progress") or event.get("supplement") or event.get("explicit_material"):
            kind = "progress" if event.get("progress") and not event.get("explicit_material") else "supplement"
            items[floor] = dict(floor=str(floor), summary=summary, scene="progress", kind=kind, status="reference")
        return
    kind = "payment" if "payment" in flags else "review" if scene != "progress" else "question"
    item = dict(floor=str(floor), summary=summary, scene=scene, kind=kind, status="open",
                digest=event.get("digest", ""), updated=event.get("updated", ""),
                payment_requested="payment" in flags, follow_up="")
    if "payment" in flags:
        item.update(part=event.get("part", ""), payment_only=flags == {"payment"})
    if prior:
        active.pop(int(prior["floor"]))
        prior.update(status="handled", resolution="已收到补充材料")
        item.update(kind="supplement", scene=prior["scene"], origin_floor=prior["floor"],
                    follow_up=prior.get("follow_up", ""), reply_floor=prior["reply_floor"],
                    payment_requested=prior["payment_requested"] or item["payment_requested"])
    active[floor] = items[floor] = item


def _decision(event, items, active, result):
    choice = event["decision"]
    target = int(event.get("request_floor") or event.get("reply_to") or 0)
    if not target and len(active) == 1 and (
            not event.get("notice_digest") or choice in ("待补充说明", "待定论")):
        target = next(iter(active))
    prior = active.get(target)
    if not prior and choice == "待补充说明" and event.get("review_scene") and target and target not in items:
        prior = active[target] = items[target] = dict(
            floor=str(target), scene=event["review_scene"], kind="review", status="open",
            summary=event.get("request_summary", ""), digest="", updated="", payment_requested=False)
    if not prior:
        return
    if event.get("request_hash") and prior["digest"] and prior["digest"] != event["request_hash"]:
        prior["revised"] = True
        result["warning"] = f"申请人修订了第 {target} 楼，请重新核对"
        return
    if choice == "回应问题" and prior["scene"] != "progress":
        return
    if choice in ("通过评审", "同意拨款", "通过评审 + 同意拨款") and prior["scene"] == "progress":
        return
    if (not event.get("request_hash") and prior.get("updated")
            and (event.get("posted_at") or event.get("published_at")) and not _predates(prior, event)):
        prior["revised"] = True
        result["warning"] = f"申请人修订了第 {target} 楼，请重新核对"
        return
    prior.update(reply_floor=str(event["floor"]), resolution=choice)
    if choice == "待补充说明":
        prior.update(status="waiting", follow_up=event.get("follow_up") or event.get("public_note", ""))
    elif choice == "待定论":
        prior["status"] = "acknowledged"
    else:
        prior["status"] = "handled"
        active.pop(target)


def _reason(req):
    if req["status"] == "waiting":
        return "等待申请人补充材料"
    if req["status"] == "acknowledged":
        return "已发送阶段性回复，待正式评审"
    if req.get("origin_floor"):
        return "收到补充材料，请复核"
    if req["scene"] == "final":
        return "申请最终验收或尾款"
    if req["kind"] == "payment":
        if re.search(r"提前|预付|\b(?:early|advance)\b", req["summary"], re.I):
            return "申请人请求提前发放阶段款"
        return "申请人请求发放阶段款"
    return "申请阶段性交付评审" if req["scene"] == "milestone" else "申请人提出问题"


def project(events, result, receipts):
    """Keep the action target separate from the newest-first transcript."""
    active, items = {}, {}
    finished = ""
    for event in events:
        if finished:
            break
        if event.get("applicant"):
            _applicant(event, items, active)
            continue
        choice = event.get("decision")
        if choice in _TERMINAL:
            finished = choice
            for item in active.values():
                item.update(status="handled", reply_floor=str(event["floor"]), resolution=choice)
            active.clear()
        elif choice in _DECISIONS:
            _decision(event, items, active, result)
        if event["floor"] in receipts:
            _payment(event, receipts[event["floor"]], items, active)

    result["review_items"] = [{k: items[f][k] for k in _PUBLIC if k in items[f]} for f in sorted(items, reverse=True)]
    if finished:
        result.update(reason="此前已发布 · " + finished, quiet=True, waiting=False, terminal=True,
                      recommendation="", needs_reply=False, request_floor="", request_summary="",
                      request_hash="", request_updated_at="", reminder_level="")
        return
    if not active:
        return
    ordered = [active[f] for f in sorted(active, reverse=True)]
    req = min(ordered, key=lambda r: ({"open": 0, "acknowledged": 1, "waiting": 2}[r["status"]],
                                      _PRIORITY[r["scene"]]))
    waiting, scene = req["status"] == "waiting", req["scene"]
    # Legacy clients consume a single text field. Never bind this aggregate
    # to a new decision; use primary_summary with the selected floor/hash.
    summary = "\n".join(f"#{r['floor']} {r['summary']}" for r in ordered if (r["status"] == "waiting") == waiting)
    result.update(scene=scene, suggested_scene=scene, reason=_reason(req), request_floor=req["floor"],
                  request_summary=summary[:1000], primary_summary=req["summary"],
                  request_updated_at=req["updated"], request_hash=req["digest"],
                  follow_up=req.get("follow_up", ""), payment_requested=req["payment_requested"],
                  requests=[dict(floor=r["floor"], summary=r["summary"], scene=r["scene"],
                                 waiting=r["status"] == "waiting") for r in ordered[:10]],
                  waiting=waiting, quiet=waiting, needs_reply=req["status"] == "open",
                  reminder_level="", recommendation="回应问题" if scene == "progress" and not waiting else "")
