"""Validate transfer evidence in the same transaction as a draft write or link."""
import json
import re
from decimal import Decimal, InvalidOperation

from . import first_payment, funding_notices, notice_scope, settlement


_MISMATCH = "打款通知与凭据不一致。请核对项目、期次、金额、地址及交易，使用完整通知重新起草。"
_WALLET = re.compile(r"\bck[bt]1[a-z0-9]+\b", re.I)
_TX_LINK = re.compile(r"\[\s*(0x[0-9a-f]{64})\s*\]\(([^)]*)\)", re.I)


def load_basis(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return {}
    return raw if isinstance(raw, dict) else {}


def receipt_keys(basis, body):
    """Same-topic draft retries include later notices, excluding paired settlement formats."""
    basis = load_basis(basis)
    keys = notice_scope.receipt_keys(basis, body)
    context = load_basis(basis.get("draft_context"))
    payment = load_basis(load_basis(context.get("materials")).get("payment"))
    if payment.get("tx_hash"):
        keys.add(str(payment["tx_hash"]).lower())
    elif not keys and not context.get("settlement_receipt") and "0x" in body.lower():
        if legacy := funding_notices.extract(body).get("payment"):
            keys.add(legacy["tx_hash"])
    return keys


def _amount(value):
    try:
        return Decimal(str(value).replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError(_MISMATCH) from exc


def fields(text):
    """Transient only. Capture both visible values and transaction link destinations."""
    text = funding_notices._plain(text)
    try:
        hashes = settlement._note_hashes(text)
        if any(label.lower() != settlement._transaction(url) for label, url in _TX_LINK.findall(text)):
            hashes = {None}
    except ValueError:
        hashes = {None}
    parts = {m[2].lower() if m[2] else first_payment._LATER_NAMES[m[1] or m[3] or m[0]]
             for m in first_payment._NUMBERED.finditer(text)}
    if first_payment._FIRST.search(text):
        parts.add("first")
    clauses = [line for line in first_payment._PAID_CLAUSES.split(text) if first_payment._PAID_AMOUNT.search(line)]
    uncertain = any(first_payment._NOT_PAID.search(line) for line in clauses)
    paid = [line for line in clauses if settlement._PAID.search(line) or re.search(r"\bsent\s+[0-9]", line, re.I)]
    final = {_amount(n) for line in paid if settlement._FINAL.search(line) and not settlement._UNCERTAIN.search(line)
             for n in settlement._CKB.findall(line)}
    amounts = {(_amount(n), c.upper()) for n, c in first_payment._PAID_AMOUNT.findall(text)}
    amounts.update((_amount(m[1] + (m[2] or "")), "USD") for m in funding_notices._USD.finditer(text))
    return dict(hashes=hashes, amounts=amounts, final=final,
                parts=parts, percentages={_amount(p) for p in first_payment._PERCENT.findall(text)},
                wallets=set(_WALLET.findall(text)), uncertain=uncertain, asserted=bool(paid))


def _matches(payment, details):
    part = "first" if payment.get("first") else payment.get("installment")
    return (part and payment.get("installment", part) == part and details["asserted"] and not details["uncertain"]
            and details["hashes"] == {str(payment.get("tx_hash")).lower()}
            and details["amounts"] == {(_amount(payment.get("amount")), payment.get("currency"))}
            and details["wallets"] == ({payment["wallet"]} if payment.get("wallet") else set())
            and details["percentages"] == ({_amount(payment["percent"])} if payment.get("percent") else set())
            and (details["parts"] == {part} or (not details["parts"] and part == "first")))


def _replacement(topic, old, body):
    """Only a canonical, independently corroborated notice may replace stored facts."""
    from . import funding_evidence
    from .review_basis import clean_basis_markers

    clean = notice_scope._plain
    core = notice_scope._SIGNATURE.sub("", notice_scope._GREETING.sub("", clean(body)))
    if old.get("first"):
        payment = notice_scope._standard(core)
    else:
        payment = first_payment.later_facts([body])
        if payment:
            payment["update_date"] = old.get("update_date", "")
            if core != clean(clean_basis_markers(first_payment.later_body(payment))):
                raise ValueError(_MISMATCH)
    if not payment or old.get("currency") != "CKB" or payment["currency"] != "CKB":
        raise ValueError(_MISMATCH)
    part = "first" if old.get("first") else old.get("installment")
    proof = funding_evidence.verified(topic).get(payment["tx_hash"].lower())
    if (not proof or proof.get("part") != part or payment.get("installment", "first") != part
            or _amount(proof["amount"]) != _amount(payment["amount"])
            or old.get("wallet", "") != payment["wallet"]
            or _amount(proof.get("percent") or old.get("percent") or 0) != _amount(payment["percent"] or 0)):
        raise ValueError(_MISMATCH)
    return payment


def _record_change(basis, payment, body, actor, now):
    from .review_basis import generation_sources

    materials = basis["draft_context"]["materials"]
    history = basis.setdefault("payment_edits", [])
    history.append(dict(actor=actor, at=now, before=materials["payment"], after=payment,
                        supplement=materials.pop("supplement", "")))
    materials["payment"] = payment
    mapping = basis.get("paragraph_evidence")
    if isinstance(mapping, dict):
        source = generation_sources(dict(draft_basis={"draft_context": {"materials": {"payment": payment}}},
                                         is_pre_review=False))["PAY"]
        source["label"] = "本项目已核对的打款记录"
        # Do not leave a previous transfer in the active supplement citations.
        sources = mapping.setdefault("sources", {})
        retired = {k for k in sources if k == "PAY" or re.fullmatch(r"S\d+", k)}
        history[-1]["sources"] = {k: sources.pop(k) for k in retired}
        sources["PAY"] = source
        mapping["paragraphs"] = [p for p in mapping.get("paragraphs", []) if isinstance(p, dict)
                                 and retired.isdisjoint(p.get("source_ids", []))]
        for paragraph in body.split("\n\n"):
            if any(pattern.search(paragraph) for pattern in (
                    first_payment._HASH, _WALLET, first_payment._PAID_AMOUNT)):
                mapping["paragraphs"].append(dict(source_ids=["PAY"], text=paragraph))


def validate(conn, topic, basis, body, *, before=None, actor=None, now=None, public=None):
    """Return whether this edit replaced the structured receipt. All failures abort the write."""
    from . import payment_guard

    context = load_basis(basis.get("draft_context"))
    proof = context.get("settlement_receipt")
    if proof:
        if not isinstance(proof, dict) or not proof.get("amount"):
            raise ValueError(_MISMATCH)
        payment_guard.validate(conn, topic, dict(proof, part="final"))
        details = fields(body)
        if details["hashes"] != {proof["tx_hash"].lower()} or details["final"] != {_amount(proof["amount"])}:
            raise ValueError("结项通知与尾款凭据不一致，请核对交易和实付金额。")
        if public is not None and public != details:
            raise ValueError("论坛回帖与结项付款凭据不一致，请核对关联楼层。")
        return False
    payment = load_basis(context.get("materials")).get("payment")
    if not payment:
        # A manually pasted receipt has no draft_context. Check transaction ownership
        # without inferring payment authority from arbitrary prose.
        if before is not None:
            previous = receipt_keys(basis, before)
            if previous != receipt_keys(basis, body) or previous and fields(before) != fields(body):
                raise ValueError("请单独起草打款通知，不能用普通改稿添加、移除或变更付款凭据。")
        if "0x" in body.lower():
            legacy = notice_scope._classify(basis, body) or funding_notices.extract(body).get("payment")
            if legacy:
                payment_guard.validate(conn, topic, legacy)
                if public is not None and fields(body) != public:
                    raise ValueError(_MISMATCH)
        return False
    if not isinstance(payment, dict):
        raise ValueError(_MISMATCH)
    details = fields(body)
    changed = not _matches(payment, details)
    if changed:
        if before is None:
            raise ValueError(_MISMATCH)
        payment = _replacement(topic, payment, body)
        if not _matches(payment, details):
            raise ValueError(_MISMATCH)
    elif before is not None and fields(before)["parts"] != details["parts"]:
        raise ValueError(_MISMATCH)
    if public is not None and details != public:
        raise ValueError("论坛回帖的打款信息与当前通知不一致，请核对项目和楼层。")
    payment_guard.validate(conn, topic, payment)
    if changed:
        _record_change(basis, payment, body, actor, now)
    return changed
