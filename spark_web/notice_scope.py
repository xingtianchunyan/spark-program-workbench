"""Classify replies that do not answer the weekly review, without rewriting history."""
import json
import re
from decimal import Decimal

from . import first_payment, template_catalog


_GREETING = re.compile(r"^hi (?:@[\w.-]+|\[@([\w.-]+)\]\(https://talk\.nervos\.org/u/\1\)) *, ")
_SIGNATURE = re.compile(r" best, [\w.-]+(?: on behalf of the spark program committee)?$")
_GROUPED = re.compile(r"\b[0-9]{1,3}(?:,[0-9]{3})+(?=(?:\.[0-9]+)? ckb\b)")
_DECIMAL_CKB = re.compile(r"\b[0-9]+\.[0-9]{1,8}(?= ckb\b)")
_RECEIPT = re.compile(" " + template_catalog._RECEIPT_REQUEST.pattern +
                      r"(?: (?:and )?we look forward to your first update\.)?$", re.I)


def _plain(body):
    text = body.replace("\\\r\n", " ").replace("\\\n", " ").replace("’", "'").replace("`", "")
    text = _GROUPED.sub(lambda m: m[0].replace(",", ""), " ".join(text.lower().split()))
    return _DECIMAL_CKB.sub(lambda m: m[0].rstrip("0").rstrip("."), text)


def _matches(payment, text):
    """Allow known receipt-only wording. Any other sentence keeps the normal review guard."""
    # Compare complete paragraphs, including all transaction references, after
    # removing only the acknowledgement request. Never ignore arbitrary suffixes.
    statement, wallet, transfer, _ = first_payment.BODY.format(**payment).split("\n\n")
    core = _RECEIPT.sub("", text)
    if core in (_plain(statement), _plain(statement + " " + transfer)):
        return True
    if not payment["wallet"]:
        return False
    earlier = "Sent {amount} CKB ({percent}%) to {wallet}. Transaction {tx_hash}.".format(**payment)
    return core in (_plain(" ".join((statement, wallet, transfer))), _plain(earlier))


def _standard(text):
    """Require the whole original template, a valid wallet and one linked transaction."""
    if not text.startswith("the first installment ("):
        return None
    try:
        payment = first_payment.facts([text])
    except first_payment.FirstPaymentError:
        return None
    return payment if payment and text == _plain(first_payment.BODY.format(**payment)) else None


def _basis(basis):
    if isinstance(basis, str):
        try:
            basis = json.loads(basis)
        except (ValueError, RecursionError):
            return None
    return basis if isinstance(basis, dict) else None


def standalone(basis) -> bool:
    """Only explicitly marked, unbound drafts may leave a decision slot open."""
    basis = _basis(basis)
    if not basis or basis.get("standalone") is not True:
        return False
    from .meeting_drafts import protected_source
    context = basis.get("draft_context", {})
    if (not isinstance(context, dict) or context.get("kind", "reply") not in ("reply", "report")
            or protected_source(basis) or basis.get("resolution_fingerprint") or basis.get("supplement_week")
            or context.get("proposal_outcome")):
        return False
    materials = context.get("materials", {})
    situation = context.get("draft_situation", {})
    return (isinstance(materials, dict) and "payment" not in materials
            and isinstance(situation, dict) and not situation.get("recorded_decision"))


def outside_round(basis, body) -> bool:
    """Keep both kinds of independent replies in the audit trail and review queue."""
    data = _basis(basis)
    return standalone(data) or bool(first_notice(data, body))


def _classify(basis, body):
    if not isinstance(body, str) or "ckb" not in body.lower() or "```" in body:
        return None
    basis = _basis(basis)
    if basis is None or any(basis.get(k) for k in (
            "meeting_id", "resolution", "notice_format", "pre_review_decision", "minutes_batch")):
        return None
    context = basis.get("draft_context", {})
    if (not isinstance(context, dict) or context.get("kind", "reply") != "reply"
            or any(context.get(k) for k in ("approval", "fixed_decision", "notice_format", "settlement_receipt"))):
        return None
    opinions = context.get("committee_opinions", {})
    materials = context.get("materials", {})
    if not isinstance(opinions, dict) or opinions.get("formal_review") or not isinstance(materials, dict):
        return None

    text = _SIGNATURE.sub("", _GREETING.sub("", _plain(body)))
    if "payment" not in materials:
        return _standard(text)

    payment = materials["payment"]
    if (not isinstance(payment, dict) or payment.get("first") is not True
            or payment.get("installment", "first") != "first" or payment.get("currency") != "CKB"):
        return None
    amount = str(payment.get("amount", ""))
    percent = str(payment.get("percent", ""))
    tx = payment.get("tx_hash")
    wallet = payment.get("wallet", "")
    if (not re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,8})?", amount)
            or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?", percent)
            or not 0 < Decimal(percent) <= 100 or Decimal(amount.replace(",", "")) <= 0
            or not isinstance(tx, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", tx)
            or not isinstance(wallet, str) or (wallet and not re.fullmatch(r"ckb1[a-z0-9]{20,}", wallet))):
        return None
    fields = dict(amount=amount, percent=percent, tx_hash=tx.lower(), wallet=wallet)
    if _matches(fields, text):
        return fields
    # An edited receipt can still be unambiguously a notification. Preserve
    # both deduplication keys but do not pick a financial value for display.
    posted = _standard(text)
    return dict(posted, original_tx=tx.lower()) if posted else None


def first_notice(basis, body, *, topic=None, floor=None) -> dict | None:
    """Return only the presentation fields, never a transaction or wallet."""
    payment = _classify(basis, body)
    if payment and topic and floor:
        from . import funding_evidence
        try:
            source = funding_evidence.collect(topic)
            if source.indexed or "original_tx" in payment:
                match = funding_evidence.corroborated(body, floor, source.verified)
                if not match or match["part"] != "first":
                    return dict(conflict=True)
                return dict(amount=match["amount"], percent=payment["percent"], currency="CKB")
        except (ValueError, ArithmeticError, AttributeError, TypeError, KeyError):
            return dict(conflict=True)
    if payment and "original_tx" in payment:
        return dict(conflict=True)
    if payment:
        return dict(amount=payment["amount"].replace(",", ""), percent=payment["percent"], currency="CKB")
    return None


def receipt_keys(basis, body) -> set[str]:
    """Internal deduplication keys for a standalone notice."""
    payment = _classify(basis, body)
    if not payment:
        return set()
    tx = payment["tx_hash"].lower()
    return {tx, payment.get("original_tx", tx)}
