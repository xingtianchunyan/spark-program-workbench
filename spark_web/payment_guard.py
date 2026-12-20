"""Guard payment ownership inside the draft/settlement writer's transaction.

No network or recursive balance queries. A verified recipient wins over stale copies
in other projects. Without that evidence, conflicting claims need review.
"""
import json
import re
from decimal import Decimal

from . import chain, funding_evidence, funding_notices, notice_scope, settlement, timeline_history, tracking_payouts
from .timeline_funding_history import HISTORY
from .timeline_payout_history import REPORTS


def round_id(topic):
    topic = str(topic)
    if topic in timeline_history.AIRFI:
        return timeline_history.AIRFI[0]
    return timeline_history.COMPLETED_BY_TOPIC.get(topic, topic)


def _object(value):
    return value if isinstance(value, dict) else {}


def _load(raw):
    try:
        return _object(json.loads(raw))
    except (TypeError, ValueError, RecursionError):
        return {}


def _hash(payment):
    return str(_object(payment).get("tx_hash") or "").lower()


def _claims(rows, tx):
    """Return verified transfers separately from notices awaiting verification."""
    confirmed, claimed = {}, set()
    for topic in rows.keys() | HISTORY.keys():
        row = rows.get(topic, {})
        # A superseded notice can flag a possible duplicate, but only current
        # evidence may establish the rightful recipient.
        if any(_hash(_object(n).get("payment")) == tx
               for source in (HISTORY.get(topic), row.get("funding_notices"))
               for n in _object(source).values()):
            claimed.add(round_id(topic))
            proof = funding_evidence.verified(topic, row).get(tx)
            if proof:
                confirmed[round_id(topic)] = proof
    # The archive also covers separate completion reports, closures and
    # retired currencies. A payer-only match cannot attest the recipient.
    for topic in REPORTS.keys() | {k for k, row in rows.items() if row.get("payout_report")}:
        row = rows.get(topic, {})
        group = round_id(topic)
        report = REPORTS.get(topic) or _object(row.get("payout_report"))
        for item in report.get("payments") or ():
            if _hash(item) != tx:
                continue
            claimed.add(group)
            peers = (r for k, r in rows.items() if round_id(k) == group)
            active, changed = tracking_payouts._evidence(dict(
                topic_id=topic, current_status=row.get("current_status", report.get("status")),
                payout_report=row.get("payout_report")), peers)
            if changed or active != report:
                continue
            if (item.get("match") is True and item.get("value") and item.get("unit") in tracking_payouts.ASSETS
                    and item.get("block") and (item.get("outputs") or "index" in item)):
                confirmed.setdefault(group, dict(amount=item["value"], currency=item["unit"]))
    return confirmed, claimed


def _other_record(conn, group, tx, *, pending=False):
    # Filter in SQL before parsing. A hash in an example, quoted post, old
    # revision, supplement or application is never a payment claim by itself.
    for topic, raw, body, floor in conn.execute("""
            SELECT topic_id,basis_json,draft_content,published_floor FROM review_drafts
            WHERE (? OR published_floor IS NOT NULL)
              AND (instr(lower(basis_json), ?) OR instr(lower(draft_content), ?))""",
            (pending, tx, tx)):
        if round_id(topic) == group:
            continue
        basis = _load(raw)
        ctx = _object(basis.get("draft_context"))
        if _hash(ctx.get("settlement_receipt")) == tx:
            return True
        payment = _object(ctx.get("materials")).get("payment")
        if floor or not payment:
            # A corrected public receipt supersedes an older transaction
            # still present in the original draft context. A complete pasted
            # notice may also be pending with no structured material at all.
            payment = funding_notices.extract(body).get("payment") or payment
        if _hash(payment) == tx:
            return True
    for key, raw in conn.execute("""SELECT key,value FROM meta
            WHERE key GLOB 'execution_history:*' AND instr(lower(value), ?)""", (tx,)):
        if round_id(key.split(":", 1)[1]) != group:
            for event in _load(raw).get("events") or ():
                if not isinstance(event, dict) or not isinstance(event.get("floor"), int) or event["floor"] <= 1:
                    continue
                notice = _object(event.get("funding_notice"))
                if not event.get("applicant") and _hash(notice.get("payment")) == tx:
                    return True
    return False


def _other_settlement(conn, group, tx, meetings):
    from . import business_records, execution_funds, legacy

    # Use the same effective revisions as the ledger, including withdrawals
    # and manual replacements. Do not recurse into a balance calculation.
    topics = {topic for topic, in conn.execute("""SELECT DISTINCT topic_id FROM async_minutes
              WHERE outcome<>'' AND instr(lower(opinions), ?)""", (tx,))}
    if meetings is None:
        meetings = legacy.load_data().get("meetings", ())
    for meeting in meetings:
        if not meeting.get("automatic"):
            for row in meeting.get("resolutions") or ():
                if tx in str(row.get("settlement_tx") or row.get("note") or "").lower():
                    topics.add(business_records.meeting_topic(row))
    return any(_hash(settlement.recorded(row)) == tx
               for topic in topics if topic and round_id(topic) != group
               for row in execution_funds.confirmed_records(conn, topic, meetings).values())


def _ownership(conn, group, tx, rows, meetings=None, *, pending=False):
    confirmed, claimed = _claims(rows, tx)
    if confirmed:
        return bool(confirmed.keys() - {group}), confirmed.get(group)
    return (bool(claimed - {group}) or _other_record(conn, group, tx, pending=pending)
            or _other_settlement(conn, group, tx, meetings)), None


def foreign_owner(conn, topic, tx, *, rows=None, meetings=None):
    """An unpublished draft alone must never invalidate an existing payment."""
    if not tx:
        return False
    group, tx = round_id(topic), str(tx).lower()
    return _ownership(conn, group, tx, funding_evidence.rows() if rows is None else rows, meetings)[0]


def _lock(wallet):
    try:
        return chain.encode_address(**chain.decode_address(wallet))
    except (chain.ChainError, ValueError, TypeError):
        return wallet


def _other_wallet(conn, rows, group, wallet):
    # Only a published first-payment notice with matching verified transfer.
    # A recipient address (including a later payment) isn't a project multisig.
    for topic, basis, body, floor in conn.execute("""SELECT topic_id,basis_json,draft_content,published_floor
            FROM review_drafts WHERE published_floor IS NOT NULL AND instr(lower(draft_content), 'ckb1')"""):
        if round_id(topic) == group:
            continue
        posted = notice_scope._classify(basis, body)
        if not posted or not posted.get("wallet") or _lock(posted["wallet"]) != wallet:
            continue
        receipts = funding_evidence.verified(topic, rows.get(topic, {}))
        proof = receipts.get(_hash(posted))
        if "original_tx" in posted and not funding_evidence.corroborated(body, floor, receipts):
            continue
        if (proof and proof.get("floor") == floor and proof.get("part") == "first"
                and Decimal(proof["amount"]) == Decimal(posted["amount"].replace(",", ""))
                and (not proof.get("percent") or Decimal(proof["percent"]) == Decimal(posted["percent"]))):
            return True
    return False


def _number(value):
    value = str(value)
    if not re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,8})?", value):
        raise ValueError("请核对实付数量和比例")
    return Decimal(value.replace(",", ""))


def validate(conn, topic, payment):
    """Check before saving a notice, editing its receipt or publishing it."""
    group, tx = round_id(topic), _hash(payment)
    if not re.fullmatch(r"0x[0-9a-f]{64}", tx):
        raise ValueError("请核对完整的打款交易哈希")
    rows = funding_evidence.rows()
    conflict, proof = _ownership(conn, group, tx, rows, pending=True)
    if conflict:
        raise ValueError("该交易已关联其他项目，请核对项目和付款凭据")
    part = payment.get("installment") or payment.get("part") or ("first" if payment.get("first") else "")
    if part and "first" in payment and payment["first"] != (part == "first"):
        raise ValueError("请核对打款期次")
    if part == "first" and not proof:
        receipts = funding_evidence.verified(str(topic), rows.get(str(topic), {}))
        if any(item["part"] == "first" and previous != tx for previous, item in receipts.items()):
            raise ValueError("本项目已有其他已核实的首款交易，请核对打款期次和交易哈希")
    if proof:
        if (payment.get("currency", "CKB") != proof.get("currency", "CKB")
                or payment.get("amount") not in (None, "") and _number(payment["amount"]) != _number(proof["amount"])):
            raise ValueError("实付金额或币种与该交易的已核收款不一致")
        if proof.get("part") and (part and proof["part"] != part
                                  or "first" in payment and payment["first"] != (proof["part"] == "first")):
            raise ValueError("打款期次与该交易的已核记录不一致")
        if (payment.get("percent") not in (None, "") and proof.get("percent")
                and _number(str(payment["percent"]).removesuffix("%")) != _number(proof["percent"])):
            raise ValueError("打款比例与该交易的已核记录不一致")
    wallet = str(payment.get("wallet") or "").lower()
    if part == "first" and wallet:
        wallet = _lock(wallet)
        if wallet == _lock(chain.MAIN_WALLET_ADDRESS) or _other_wallet(conn, rows, group, wallet):
            raise ValueError("该多签地址属于主钱包或其他项目，请核对本项目的多签地址")
