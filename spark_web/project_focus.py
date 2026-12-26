"""Read-only first-screen facts shared by the workbench and the committee panel.

This projection is not an input to voting, drafting, reminder policy or transfers.
Never return raw tracking rows, draft contexts, internal notes or signer data.
"""
from __future__ import annotations

import re

from . import execution_decisions, pending_timeout
from .committee_writing import public_text

_UNKNOWN = "待核对"
_NUMBER = r"[0-9][0-9,]{0,18}(?:\.[0-9]{1,8})?"
_UNIT = r"(?:美元|美金|USD[IT]?(?![A-Za-z])|CKB(?![A-Za-z])|[$＄])"
_BUDGET = re.compile(
    r"(?:申请金额|申请资助|资助金额|总预算|预算|\b(?:total budget|budget|funding requested|required funding|"
    r"amount requested|total requested|requested (?:amount|funding|grant)|grant amount|total funding)\b)"
    rf"[^。；;!?\n]{{0,45}}?(?:{_UNIT}\s*{_NUMBER}(?:\s*{_UNIT})?|{_NUMBER}\s*{_UNIT})", re.I)


def _brief(value, size=190):
    text = " ".join(public_text(value).split()) if isinstance(value, str) else ""
    return text[:size].rstrip() + "…" if len(text) > size else text


def _floor(value):
    return int(value) if re.fullmatch("[1-9][0-9]{0,14}", str(value)) else None


def _item(label, value, floor=None):
    item = dict(label=label, value=value or _UNKNOWN)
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
        items = [_item("上次要求", _brief(question.get("text")), asked),
                 _item("申请人后续发言", update or ("等待申请人回复" if asked else _UNKNOWN),
                       floor if update else None)]
        return "补件", items
    # Show the applicant's wording, not a unit inferred from a bare number.
    text = " ".join(public_text(body).split())
    match = _BUDGET.search(text)
    amount = match.group() if match else "未定位明确金额，请核对原帖"
    return "新案", [_item("提案", _brief(body), 1), _item("申请预算原文", amount, 1)]


def _execution(result, context):
    target = context.get("request_floor")
    request = next((r for r in context.get("review_items") or ()
                    if target and str(r.get("floor")) == str(target)), {})
    supplemental = request.get("kind") == "supplement" or request.get("status") == "waiting"
    scene = context.get("scene")
    summary = _brief(request.get("summary") or context.get("primary_summary"))
    if supplemental:
        items = [_item("上次要求", _brief(context.get("follow_up")), request.get("reply_floor"))]
        if context.get("waiting"):
            items.append(_item("补件进度", "等待申请人补充材料"))
        else:
            items.append(_item("新增材料", summary, target))
        label = "补件"
    elif scene in ("milestone", "final"):
        label = "验收"
        items = [_item("本轮申请", summary, target),
                 _item("验收类型", "最终验收" if scene == "final" else "阶段验收")]
    else:
        label = "在研"
        items = [_item("最新发言", _brief(result.get("update")), result.get("floor"))]
    if scene in ("milestone", "final"):
        # Preserve the source floor. Avoid presenting payment notices as deliverables.
        evidence = (context.get("evidence") or "").splitlines()
        shown = set()
        for line in evidence:
            match = re.match(r"^#([1-9][0-9]*) (申请人提交，待核验|原提案，须核对最终约定|委员会范围调整，待核对|委员会立项通知) · (.+)", line)
            if not match:
                continue
            floor, kind, value = match.groups()
            key = "交付材料（待验）" if kind.startswith("申请人") else "原始约定（待核）"
            if key in shown or (kind.startswith("申请人") and target and str(target) != floor):
                continue
            shown.add(key)
            items.append(_item(key, _brief(value), floor))
        if "交付材料（待验）" not in shown:
            items.append(_item("交付材料（待验）", "请逐项核对申请原帖和交付链接", target))
        if checklist := _brief(context.get("checklist")):
            items.append(_item("上次核对清单", checklist))
    if reason := _brief(context.get("reason")):
        items.append(_item("跟进提示", reason, target))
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
                rows.append(_item("原请款", _brief(original.get("summary"), 320), original["floor"]))
            rows.append(_item("本次申请", prefix + " · " + (_brief(request.get("summary"), 320) or _UNKNOWN),
                              request.get("floor")))
    if not rows and context.get("payment_requested"):
        rows.append(_item("本次申请", _brief(context.get("primary_summary")), context.get("request_floor")))
    return rows or [_item("本次申请", "未识别到待处理请款，请核对原帖")]


def _funds(result, context, ledger):
    source = ledger.get("grant_source") or ""
    match = re.fullmatch(r"https://talk[.]nervos[.]org/t/" + re.escape(result["topic_id"]) + r"/([0-9]+)", source)
    total = " / ".join(ledger[k] + " " + unit for k, unit in (("grant_usd", "USD"), ("grant_ckb", "CKB"))
                       if ledger.get(k))
    rows = [_item("批准总额", total, match[1] if match else None), *_payment_requests(context),
            _item("本次拟批", _suggestion(result, ledger))]
    for label, field in (("已批未付", "reserved_ckb"), ("实际已付", "paid_ckb"), ("可用余额", "available_ckb")):
        value = ledger.get(field)
        rows.append(_item(label, value + " CKB" if value and not ledger.get("incomplete") else _UNKNOWN))
    proofs = ledger.get("proofs")
    if not proofs:
        rows.append(_item("付款凭证", "未找到可展示的交易凭证"))
    for proof in proofs or ():
        rows.append(_item("付款凭证", proof["amount"] + " CKB · " + proof["tx"]))
    return rows


def build(conn, result, ledger, *, stale=False):
    topic = result["topic_id"]
    context = result.get("execution")
    warnings = []
    funds = []
    if stale:
        warnings.append("跟帖未完整获取，保留上次内容，请核对原帖")
    if context is not None:
        scene, items = _execution(result, context)
        funds = _funds(result, context, ledger)
        warnings.append(context.get("warning"))
    elif result["bucket"] == "in_progress":
        scene, items = "在研", [_item("历史记录", "归档项目，请按对应周核对")]
    else:
        pending = (pending_timeout.read(conn, topic) if result["bucket"] == "pending"
                   and not result.get("archived") else {})
        scene, items = _proposal(result, pending)
        if pending.get("state") == "unknown":
            warnings.append("未能完整核实补件记录")
    return dict(scene=scene, items=items, funds=funds,
                warning=" · ".join(dict.fromkeys(filter(None, warnings))))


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
    result["focus"]["items"].append(_item("更新约定", " · ".join(filter(None, details))))
