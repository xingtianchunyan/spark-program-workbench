"""Read-only first-screen facts shared by the workbench and the committee panel.

This projection is not an input to voting, drafting, reminder policy or transfers.
Never return raw tracking rows, draft contexts, internal notes or signer data.
"""
from __future__ import annotations

import re

from . import execution_decisions, pending_timeout, request_language
from .committee_writing import public_text

_UNKNOWN = "待核对"
_SCENES = {"proposal": "新案", "supplement": "补件", "progress": "在研", "acceptance": "验收"}
_NUMBER = r"[0-9][0-9,]{0,18}(?:\.[0-9]{1,8})?"
_UNIT = r"(?:美元|美金|USD[IT]?(?![A-Za-z])|CKB(?![A-Za-z])|[$＄])"
_BUDGET = re.compile(
    r"(?:申请金额|申请资助|资助金额|总预算|预算|\b(?:total budget|budget|funding requested|required funding|"
    r"amount requested|total requested|requested (?:amount|funding|grant)|grant amount|total funding)\b)"
    rf"[^。；;!?\n]{{0,45}}?(?:{_UNIT}\s*{_NUMBER}(?:\s*{_UNIT})?|{_NUMBER}\s*{_UNIT})", re.I)


def _brief(value, size=190):
    text = " ".join(public_text(value).split()) if isinstance(value, str) else ""
    return request_language.amount_excerpt(request_language.display_excerpt(text), size + 1)


def _floor(value):
    return int(value) if re.fullmatch("[1-9][0-9]{0,14}", str(value)) else None


_LABELS = {
    "previous_request": "上次要求",
    "applicant_reply": "申请人后续发言",
    "proposal": "提案",
    "budget_quote": "申请预算原文",
    "supplement_status": "补件进度",
    "new_material": "新增材料",
    "current_request": "本轮申请",
    "acceptance_type": "验收类型",
    "latest_post": "最新发言",
    "deliverables": "交付材料（待验）",
    "terms": "原始约定（待核）",
    "checklist": "上次核对清单",
    "followup": "跟进提示",
    "previous_payment": "原请款",
    "payment_request": "本次申请",
    "grant": "批准总额",
    "suggestion": "本次拟批",
    "reserved_ckb": "已批未付",
    "paid_ckb": "实际已付",
    "available_ckb": "可用余额",
    "proof": "付款凭证",
    "archive": "历史记录",
    "update_agreement": "更新约定",
}


def _item(key, value, floor=None):
    item = dict(key=key, label=_LABELS[key], value=value or _UNKNOWN)
    if number := _floor(floor):
        item["floor"] = number
    return item


def _proposal(result, pending):
    body = result.get("body") or ""
    if result["bucket"] == "pending":
        question = pending.get("last_question") or {}
        asked = _floor(question.get("floor") or pending.get("request_floor"))
        floor = _floor(result.get("floor"))
        update = _brief(result.get("update")) if floor and floor > (asked or 1) else ""
        items = [_item("previous_request", _brief(question.get("text")), asked),
                 _item("applicant_reply", update or ("等待申请人回复" if asked else _UNKNOWN),
                       floor if update else None)]
        return "supplement", items
    # Show the applicant's wording, not a unit inferred from a bare number.
    text = " ".join(public_text(body).split())
    match = _BUDGET.search(text)
    amount = match.group() if match else "未定位明确金额，请核对原帖"
    return "proposal", [_item("proposal", _brief(body), 1), _item("budget_quote", amount, 1)]


def _execution(result, context):
    target = context.get("request_floor")
    request = next((r for r in context.get("review_items") or ()
                    if target and str(r.get("floor")) == str(target)), {})
    supplemental = request.get("kind") == "supplement" or request.get("status") == "waiting"
    scene = context.get("scene")
    summary = _brief(request.get("summary") or context.get("primary_summary"))
    if supplemental:
        items = [_item("previous_request", _brief(context.get("follow_up")), request.get("reply_floor"))]
        if context.get("waiting"):
            items.append(_item("supplement_status", "等待申请人补充材料"))
        else:
            items.append(_item("new_material", summary, target))
        label = "supplement"
    elif scene in ("milestone", "final"):
        label = "acceptance"
        items = [_item("current_request", summary, target),
                 _item("acceptance_type", "最终验收" if scene == "final" else "阶段验收")]
    else:
        label = "progress"
        items = [_item("latest_post", _brief(result.get("update")), result.get("floor"))]
    if scene in ("milestone", "final"):
        # Preserve the source floor. Avoid presenting payment notices as deliverables.
        evidence = (context.get("evidence") or "").splitlines()
        shown = set()
        for line in evidence:
            match = re.match(r"^#([1-9][0-9]*) (申请人提交，待核验|原提案，须核对最终约定|委员会范围调整，待核对|委员会立项通知) · (.+)", line)
            if not match:
                continue
            floor, kind, value = match.groups()
            key = "deliverables" if kind.startswith("申请人") else "terms"
            if key in shown or (kind.startswith("申请人") and target and str(target) != floor):
                continue
            shown.add(key)
            items.append(_item(key, _brief(value), floor))
        if "deliverables" not in shown:
            items.append(_item("deliverables", "请逐项核对申请原帖和交付链接", target))
        if checklist := _brief(context.get("checklist")):
            items.append(_item("checklist", checklist))
    if reason := _brief(context.get("reason")):
        items.append(_item("followup", reason, target))
    return label, items


def _suggestion(result, ledger):
    if ledger.get("approved_ckb"):
        return ledger["approved_ckb"] + " CKB（本轮已批，已计入账目）"
    if result.get("budget_conflict"):
        return "委员金额意见不一致，待核对"
    value = result.get("suggested_budget")
    if not execution_decisions.valid_funding(value):
        return _UNKNOWN
    value = value.strip()
    if re.fullmatch(r"[0-9.]+", value):
        value += " USD"
    if value.endswith(("%", "％")):
        value = "立项总额的 " + value
    basis = {"cut": "扣减", "total": "累计核定", "add": "本次补发", "legacy": "口径待核对"}.get(
        result.get("suggested_budget_basis"), "本次")
    return f"{basis} {value}（委员建议，未计入账目）"


def _payment_requests(context):
    rows = []
    by_floor = {str(r.get("floor")): r for r in context.get("review_items") or ()}
    for request in by_floor.values():
        state = (request.get("matters") or {}).get("payment")
        if state in ("open", "waiting", "acknowledged"):
            prefix = {"open": "待处理", "waiting": "待补件", "acknowledged": "待正式评审"}[state]
            # A supplement can carry forward a financial request from a prior floor.
            original = by_floor.get(str(request.get("origin_floor")), {})
            if original.get("matters", {}).get("payment"):
                rows.append(_item("previous_payment", _brief(original.get("summary"), 320), original["floor"]))
            rows.append(_item("payment_request", prefix + " · " + (_brief(request.get("summary"), 320) or _UNKNOWN),
                              request.get("floor")))
    if not rows and context.get("payment_requested"):
        rows.append(_item("payment_request", _brief(context.get("primary_summary")), context.get("request_floor")))
    return rows or [_item("payment_request", "未识别到待处理请款，请核对原帖")]


def _funds(result, context, ledger):
    source = ledger.get("grant_source") or ""
    match = re.fullmatch(r"https://talk[.]nervos[.]org/t/" + re.escape(result["topic_id"]) + r"/([0-9]+)", source)
    total = " / ".join(ledger[k] + " " + unit for k, unit in (("grant_usd", "USD"), ("grant_ckb", "CKB"))
                       if ledger.get(k))
    rows = [_item("grant", total, match[1] if match else None), *_payment_requests(context),
            _item("suggestion", _suggestion(result, ledger))]
    for field in ("reserved_ckb", "paid_ckb", "available_ckb"):
        value = ledger.get(field)
        rows.append(_item(field, value + " CKB" if value and not ledger.get("incomplete") else _UNKNOWN))
    proofs = ledger.get("proofs")
    if not proofs:
        rows.append(_item("proof", "未找到可展示的交易凭证"))
    for proof in proofs or ():
        rows.append(_item("proof", proof["amount"] + " CKB · " + proof["tx"]))
    return rows


def build(conn, result, ledger, *, stale=False, structured=False):
    topic = result["topic_id"]
    context = result.get("execution")
    warnings = []
    funds = []
    if stale:
        warnings.append("跟帖未完整获取，保留上次内容，请核对原帖")
    if context is not None:
        scene, items = _execution(result, context)
        if structured and ledger.get("incomplete"):
            ledger = dict(ledger, grant_usd="", grant_ckb="", approved_ckb="", proofs=[])
        funds = _funds(result, context, ledger)
        warnings.append(context.get("warning"))
    elif result["bucket"] == "in_progress":
        scene, items = "progress", [_item("archive", "归档项目，请按对应周核对")]
    else:
        pending = (pending_timeout.read(conn, topic) if result["bucket"] == "pending"
                   and not result.get("archived") else {})
        scene, items = _proposal(result, pending)
        if pending.get("state") == "unknown":
            warnings.append("未能完整核实补件记录")
    focus = dict(scene=_SCENES[scene], items=items, funds=funds,
                 warning=" · ".join(dict.fromkeys(filter(None, warnings))))
    if structured:
        focus.update(code=scene, stale=bool(stale))
    else:
        for row in items + funds:
            row.pop("key")
    return focus


def with_agreement(result):
    """After server decoration, reuse exactly the same public, timezone-aware agreement."""
    if not result or not result.get("focus"):
        return
    public = (result.get("execution") or {}).get("update_agreement")
    if not public:
        return
    details = [public.get(key) for key in ("status_label", "original", "beijing", "notice")]
    if public.get("first_due"):
        details.append("首报 " + public["first_due"])
    row = _item("update_agreement", " · ".join(filter(None, details)))
    if "code" not in result["focus"]:
        row.pop("key")
    result["focus"]["items"].append(row)
