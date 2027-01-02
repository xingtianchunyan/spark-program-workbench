"""Read-only projection of applicant matters, replies and verified installment notices."""
from datetime import datetime
import re

from . import funding_evidence, funding_notices, payment_guard, review_amendments

_TERMINAL = {"通过并结项", "部分通过并结项", "关停项目", "关停并部分拨款", "关停且不再拨款", "完成", "关闭"}
_DECISIONS = {"待补充说明", "通过评审", "未通过评审", "同意拨款", "通过评审 + 同意拨款", "回应问题", "待定论"}
_PRIORITY = {"final": 0, "milestone": 1, "progress": 2}
_PUBLIC = ("floor", "summary", "scene", "kind", "status", "reply_floor", "payment_floor", "origin_floor", "resolution",
           "matters", "review_reply_floor", "funding_reply_floor", "change_type", "replaced_by", "pending_change")
_INSTALLMENTS = {"second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "midterm"}
_AMOUNT = re.compile(r"\d\s*(?:%|％|CKB|USD|美元)|(?:USD|CKB|\$)\s*\d", re.I)


def requested_part(text, *, post=""):
    # An event/weekly report number or an incidental mention of an earlier
    # installment cannot identify which request a transfer settled.
    matches = list(funding_notices._INSTALLMENT.finditer(text))
    if len(matches) != 1 or _AMOUNT.search(post or text):
        return ""
    match = matches[0]
    if match["cn"] and not re.match(r"(?:中期款|尾款|第.[期笔次]\s*(?:的)?(?:资金|款|付款|拨款|请款|支付|发放|资助))",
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


def _pending(item):
    return {k for k, state in item["matters"].items() if state != "handled"}


def _settle(item, active, resolved, resolution, *, reply_floor=""):
    """Keep one transcript entry per floor, but close only explicitly addressed matters."""
    matched = _pending(item) & resolved
    if not matched:
        return
    for matter in matched:
        item["matters"][matter] = "handled"
    if reply_floor:
        item["reply_floor"] = reply_floor
        if "review" in matched:
            item["review_reply_floor"] = reply_floor
        if "payment" in matched:
            item["funding_reply_floor"] = reply_floor
    remaining = _pending(item)
    item.update(resolution=resolution, payment_requested="payment" in remaining)
    if not remaining:
        item["status"] = "handled"
        active.pop(int(item["floor"]), None)
    elif "payment" in remaining:
        item.update(kind="payment", resolution=resolution + "，请款仍待处理")
    elif "review" in remaining:
        item.update(kind="review", resolution=resolution + "，验收仍待处理")
    else:
        item.update(kind="question", scene="progress", resolution=resolution + "，变更申请仍待处理")


def _payment(event, part, items, active):
    candidates = [r for r in items.values() if r.get("part") == part and "payment" in r.get("matters", {})]
    if len(candidates) != 1:
        return
    item = candidates[0]
    target = event.get("request_floor") or event.get("reply_to")
    if (target and str(target) != item["floor"] or item.get("revised") or not _predates(item, event)):
        return
    item["payment_floor"] = str(event["floor"])
    # A receipt answers only its installment. It cannot stand in for a
    # deliverable review, an outstanding question or a request for materials.
    if item["status"] in ("open", "acknowledged") and item.get("receipt_eligible"):
        _settle(item, active, {"payment"}, "已核实本期收款")


def _supplements(event, active, scene):
    if not event.get("supplement") and not event.get("explicit_material"):
        return None
    if event.get("conflicting_targets"):
        return None
    reply = event.get("supplement_for") or event.get("reply_to")
    flags = set(event.get("flags", ()))
    if "payment" in flags or "change" in flags:
        return None
    if reply and event.get("explicit_material") and not flags:
        direct = active.get(reply)
        if direct and "review" in _pending(direct):
            return direct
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
    summary = event.get("summary", "")
    change = event.get("amendment")
    prior = None if change else _supplements(event, active, scene)
    replacement = None
    if change:
        related, unique = review_amendments.candidates(event, items, active)
        if unique and change["mode"] == "replace":
            replacement = related[0]
            flags.add("payment")
            scene = replacement["scene"]
        else:
            for row in related:
                row["pending_change"] = str(floor)
            flags.discard("payment")
            flags.add("question")
            if not flags & {"review", "final"}:
                scene = "progress"
    if not flags and not prior:
        if event.get("progress") or event.get("supplement") or event.get("explicit_material"):
            kind = "progress" if event.get("progress") and not event.get("explicit_material") else "supplement"
            items[floor] = dict(floor=str(floor), summary=summary, scene="progress", kind=kind, status="reference")
        return
    matters = flags & {"review", "payment", "change"}
    if not matters and flags:
        matters.add("review" if scene == "final" else "question")
    kind = "payment" if "payment" in flags else "review" if scene != "progress" else "question"
    item = dict(floor=str(floor), summary=summary, scene=scene, kind=kind, status="open",
                digest=event.get("digest", ""), updated=event.get("updated", ""), follow_up="")
    if flags == {"question"} and not prior:
        if event.get("retest"):
            item.update(kind="supplement", retest=True)
        elif event.get("subject"):
            item["subject"] = event["subject"]
    if "payment" in flags:
        item.update(part=event.get("part", ""), receipt_eligible="question" not in flags)
    if replacement:
        replacement.setdefault("replaced_by", {})["payment"] = str(floor)
        pending = replacement.pop("pending_change", None)
        if pending and (question := active.get(int(pending))) and question.get("origin_floor") == replacement["floor"]:
            _settle(question, active, {"question"}, f"已由第 {floor} 楼澄清")
        _settle(replacement, active, {"payment"}, f"请款已由第 {floor} 楼更正")
        item.update(origin_floor=replacement["floor"], change_type="replace", part=replacement.get("part", ""))
    elif change:
        item.update(change_type="clarify")
        if unique:
            item["origin_floor"] = related[0]["floor"]
    if prior:
        carried = _pending(prior) if prior["status"] == "waiting" else {"review"}
        prior["replaced_by"] = {**prior.get("replaced_by", {}), **dict.fromkeys(sorted(carried), str(floor))}
        matters.update(carried)
        _settle(prior, active, carried, "已收到补充材料")
        item.update(kind="supplement", scene=prior["scene"], origin_floor=prior["floor"],
                    follow_up=prior.get("follow_up", ""), change_type="supplement")
        if prior.get("reply_floor"):
            item["reply_floor"] = prior["reply_floor"]
    item.update(matters=dict.fromkeys(sorted(matters), "open"), payment_requested="payment" in matters)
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
            summary=event.get("request_summary", ""), digest="", updated="", payment_requested=False,
            matters={"review": "open"})
    if not prior:
        return
    if event.get("request_hash") and prior["digest"] and prior["digest"] != event["request_hash"]:
        prior["revised"] = True
        result["warning"] = f"申请人修订了第 {target} 楼，请重新核对"
        return
    if choice == "回应问题" and prior["scene"] != "progress":
        return
    if choice in ("通过评审", "未通过评审", "同意拨款", "通过评审 + 同意拨款") and prior["scene"] == "progress":
        return
    if (not event.get("request_hash") and prior.get("updated")
            and (event.get("posted_at") or event.get("published_at")) and not _predates(prior, event)):
        prior["revised"] = True
        result["warning"] = f"申请人修订了第 {target} 楼，请重新核对"
        return
    if choice in ("待补充说明", "待定论"):
        status = "waiting" if choice == "待补充说明" else "acknowledged"
        prior.update(reply_floor=str(event["floor"]), resolution=choice, status=status)
        if status == "waiting":
            prior["follow_up"] = event.get("follow_up") or event.get("public_note", "")
        for matter in _pending(prior):
            prior["matters"][matter] = status
        return
    if choice == "回应问题":
        resolved = {"question", "change"}
    elif choice == "同意拨款":
        resolved = {"payment"}
    elif choice == "通过评审 + 同意拨款" or (choice == "通过评审" and event.get("funding_action") == "approve"):
        resolved = {"review", "payment"}
        choice = "通过评审 + 同意拨款"
    else:
        resolved = set() if event.get("reply_matter") == "funding" else {"review"}
        if event.get("funding_action") == "decline":
            resolved.add("payment")
            choice = "本期不批准拨款" if "review" not in resolved else choice + "，本期不批准拨款"
    _settle(prior, active, resolved, choice, reply_floor=str(event["floor"]))


def _reason(req):
    if req.get("pending_change"):
        return f"第 {req['pending_change']} 楼涉及请款变更，待澄清"
    if req.get("change_type") == "clarify":
        return "申请人提出请款变更，待明确原申请和新金额"
    if req["status"] == "waiting":
        return "等待申请人补充材料"
    if req["status"] == "acknowledged":
        return "已发送阶段性回复，待正式评审"
    pending = _pending(req)
    if {"review", "payment"} <= pending:
        return "验收与请款均待处理，请分别核对"
    if {"review", "payment"} <= req["matters"].keys():
        if "payment" in pending:
            return "验收已有回复，请款仍待处理"
        if "review" in pending:
            return "请款已有处理记录，验收仍待处理"
    if req.get("retest") and pending == {"question"}:
        return "申请人已修复并请求复测"
    if req.get("change_type") == "replace":
        return f"申请人更正了第 {req['origin_floor']} 楼请款，请重新核对"
    if req.get("origin_floor"):
        return "收到补充材料，请复核"
    if "change" in pending:
        return "申请人请求延期或调整项目约定，请核对变更内容"
    if req["scene"] == "final":
        return "申请最终验收或尾款"
    if req["kind"] == "payment":
        if re.search(r"提前|预付|\b(?:early|advance)\b", req["summary"], re.I):
            return "申请人请求提前发放阶段款"
        return "申请人请求发放阶段款"
    return "申请阶段性交付评审" if req["scene"] == "milestone" else "申请人提出问题"


def _direct_answer(event, active):
    subject = event.get("topic_answer")
    prior = active.get(event.get("reply_to"))
    if (not subject or not prior or prior.get("subject") != subject or event.get("funding_notice")
            or prior["status"] != "open" or _pending(prior) != {"question"} or not _predates(prior, event)):
        return
    if subject == "schedule":
        _settle(prior, active, {"question"}, "已答复更新安排", reply_floor=str(event["floor"]))
    elif subject == "promotion":
        prior.update(status="acknowledged", reply_floor=str(event["floor"]), resolution="已回应推广请求，尚待跟进")
        prior["matters"]["question"] = "acknowledged"


def project(events, result, receipts, *, question_marks=None):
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
            for item in list(active.values()):
                _settle(item, active, _pending(item), choice, reply_floor=str(event["floor"]))
        elif choice in _DECISIONS:
            _decision(event, items, active, result)
        elif event.get("topic_answer"):
            _direct_answer(event, active)
        if event["floor"] in receipts:
            _payment(event, receipts[event["floor"]], items, active)

    if question_marks:
        from . import review_questions
        review_questions.project(events, items, active, question_marks)
    result["review_items"] = [{k: items[f][k] for k in _PUBLIC if k in items[f]} for f in sorted(items, reverse=True)]
    if finished:
        result.update(reason="此前已发布 · " + finished, quiet=True, waiting=False, terminal=True,
                      recommendation="", needs_reply=False, request_floor="", request_summary="",
                      request_hash="", request_updated_at="", reminder_level="")
        return
    if not active:
        return
    ordered = [active[f] for f in sorted(active, reverse=True)]
    uncertain = [r["floor"] for r in ordered if r.get("change_type") == "clarify"]
    if uncertain:
        reason = "第 " + "、".join(uncertain) + " 楼请款变更待澄清，请核对原申请及金额"
        result["warning"] = " · ".join(filter(None, [result.get("warning"), reason]))
    req = min(ordered, key=lambda r: ({"open": 0, "acknowledged": 1, "waiting": 2}[r["status"]],
                                      _PRIORITY[r["scene"]]))
    # A payment-only correction is not a second submission of the deliverables.
    # Keep a concurrent delivery on its original floor and issue the new payment separately.
    if req.get("change_type") == "replace" and _pending(req) == {"payment"}:
        original = req
        while original.get("change_type") == "replace":
            original = items[int(original["origin_floor"])]
        if "review" in _pending(original) and original["status"] == "open":
            result["warning"] = " · ".join(filter(None, [result.get("warning"),
                f"验收仍在第 {original['floor']} 楼，请款已更正，请单独核对第 {req['floor']} 楼"]))
            req = original
    waiting, scene = req["status"] == "waiting", req["scene"]
    # Legacy clients consume a single text field. Never bind this aggregate
    # to a new decision; use primary_summary with the selected floor/hash.
    # Bound the legacy aggregate at a floor boundary. Slicing at character
    # 1000 may turn the last amount into a different number.
    lines = []
    remaining = 1000
    for row in ordered:
        if (row["status"] == "waiting") != waiting:
            continue
        line = f"#{row['floor']} {row['summary']}"
        if len(line) > remaining:
            if remaining > 0:
                lines.append("…")
            break
        lines.append(line)
        remaining -= len(line) + 1
    result.update(scene=scene, suggested_scene=scene, reason=_reason(req), request_floor=req["floor"],
                  request_summary="\n".join(lines), primary_summary=req["summary"],
                  request_updated_at=req["updated"], request_hash=req["digest"],
                  follow_up=req.get("follow_up", ""), payment_requested=req["payment_requested"] and not req.get("pending_change"),
                  requests=[dict(floor=r["floor"], summary=r["summary"], scene=r["scene"],
                                 waiting=r["status"] == "waiting") for r in ordered[:10]],
                  waiting=waiting, quiet=waiting, needs_reply=req["status"] == "open",
                  reminder_level="", recommendation="回应问题" if scene == "progress" and not waiting else "")
