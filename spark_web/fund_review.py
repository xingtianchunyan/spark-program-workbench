"""Evidence-only review of an explicitly staged historical batch.

A review can explain a discrepancy but can never change an output, grant,
account balance, payment state, beneficiary or the original source record.
"""
from collections import Counter
import re

from . import fund_ledger as ledger, ledger_proof, payment_guard
from .storage import checksum

_ACTIONS = {"confirm": "confirmed", "dispute": "disputed", "reopen": "open"}
_HEX = re.compile("[a-f0-9]{64}")
_TOPIC = re.compile("[1-9][0-9]{0,17}")


class Invalid(ValueError):
    pass


class Conflict(ValueError):
    pass


def policy():
    """Committee accounting convention. This is not a statement of exchange rates."""
    return dict(settlement_asset="CKB", historical_assets=["USDI", "USDT"],
                conversion_path=["USDI", "USDT", "CKB"], conversion_basis="committee_statement",
                derive_balance_from_conversion=False, posting_allowed=False,
                payment_execution="external", payment_authorized=False)


def _topic_for(row, wallets):
    if not row:
        return ""
    keys = {ledger_proof.canonical_address("mainnet", c["address"]) for c in row["inputs"] + row["outputs"]}
    addresses = {wallets[key] for key in keys if key in wallets}
    return next(iter(addresses)) if len(addresses) == 1 else ""


def prepare(capture, registry, tracked=None, *, dispositions=None, receipts=None):
    """Join immutable observations and reviewed address evidence without moving funds."""
    from . import fund_registry, history_reconciliation
    audit = history_reconciliation.audit_capture(capture)
    basis = {} if dispositions is not None else None
    mapped = fund_registry.project(capture, registry, audit, payout_basis=basis)
    provenance = {}
    if dispositions is not None:
        from . import fund_dispositions
        provenance = fund_dispositions.apply(capture, registry, audit, mapped, dispositions, basis)
    verified = []
    if receipts is not None:
        from . import execution_receipts
        verified = execution_receipts.verify(capture, registry, receipts)
        if verified:
            provenance.update(receipt_count=len(verified), receipts_digest=checksum(receipts))
    wallets = {p["wallet"]: topic for topic, p in mapped["projects"].items()}
    txs = {t["tx_hash"].lower(): t for t in capture["transactions"]}
    refs = {r["id"]: r for r in capture.get("references", [])}
    issues = list(mapped["issues"])
    for addr, account in audit["wallets"].items():
        if account["usdi"] != "0":
            # A historical balance conflicts with a zero-balance assumption.
            # Never convert or zero it on the strength of a policy statement.
            issues.append(dict(code="legacy_asset_balance", topic_id=wallets.get(addr, ""),
                               tx_hash="", index=None, detail=dict(asset="USDI", amount=account["usdi"],
                                                                  wallet_ref=checksum(addr))))
    for line in audit["references"]["rows"]:
        if line["comparison"] == "same_value":
            continue
        ref = refs[line["id"]]
        item = dict(code=line["comparison"], topic_id=_topic_for(txs.get(line["tx_hash"]), wallets),
                    tx_hash=line["tx_hash"], index=line.get("index"),
                    detail=dict(source_id=line["id"], kind=line["kind"],
                                original_asset=ref.get("asset"), original_amount=ref.get("amount"),
                                observed_asset=line.get("asset"), observed_amount=line.get("amount")))
        issues.append(item)
    # Treat a closed project with remaining capacity as a prompt to check its
    # disposition. It is never a refund instruction or a recipient debt.
    for claim in audit["first_payments"]:
        topic = wallets.get(claim["wallet"])
        if topic:
            mapped["projects"][topic]["first_payment"] = dict(
                tx_hash=claim["tx_hash"], index=claim["index"], rounded=claim["rounding"],
                announced_ckb=ledger._amount(claim["expected_shannons"]),
                actual_ckb=ledger._amount(claim["paid_shannons"]),
                difference_ckb=ledger._amount(claim["difference_shannons"]))
    for t, projection in mapped["projects"].items():
        if tracked is not None:
            ledger.require(t in tracked, "登记项目不在此备份中")
            status = tracked[t].get("current_status")
            if status in {"Completion", "Closure"} and audit["wallets"][projection["wallet"]]["live_cells"]:
                issues.append(dict(code="closed_with_balance", topic_id=t, tx_hash="", index=None,
                                   detail=dict(status=status, balance_ckb=projection["balance_ckb"])))
    batch = dict(**provenance, digest=audit["evidence_digest"], registry_digest=checksum(registry),
                 transactions=audit["transactions"], max_block=max(t["block"] for t in txs.values()),
                 roundings=audit["first_payment_roundings"], differences=audit["reference_differences"],
                 fee_warning_shannons=audit["fee_warning_shannons"],
                 unregistered_wallets=len(capture["wallets"])-len(wallets))
    # Stable issue IDs refer to a particular observation, including the immutable
    # source set and each reference row. Repeated references are not disbursements.
    index = {}
    for item in issues:
        identifier = checksum([batch, item])
        ledger.require(identifier not in index, "重复复核项")
        index[identifier] = dict(item, issue_id=identifier)
    result = dict(batch=batch, projects=mapped["projects"], issues=[index[k] for k in sorted(index)])
    if verified:
        result["execution_outputs"] = verified
    return result


def add_decision_checks(preview, records):
    """Flag competing approvals for the same recorded round or settlement hash.

    Equal amounts in different weeks are not a duplicate request. This only
    covers requests already represented by eligible saved resolutions.
    """
    from collections import defaultdict
    by_key = defaultdict(list)
    for row in records:
        body = row["body"]
        if row["kind"] != "decision" or not body.get("eligible"):
            continue
        key = payment_guard.round_id(row["topic"]), body["week"], body["round"]
        by_key[("same_request", *key)].append(row)
        if body.get("settlement_tx"):
            by_key[("shared_transaction", body["settlement_tx"])].append(row)
    for key, group in by_key.items():
        if len(group) < 2:
            continue
        for row in group:
            item = dict(code=key[0], topic_id=row["topic"], tx_hash=row["body"].get("settlement_tx") or "",
                        index=None, detail=dict(decision_ref=row["ref"],
                                                related=sorted(x["ref"] for x in group if x != row)))
            preview["issues"].append(dict(item, issue_id=checksum([preview["batch"], item])))
    preview["issues"].sort(key=lambda i: i["issue_id"])


def sources(preview, registry, *, dispositions=None):
    """A single transaction imports these alongside existing immutable facts."""
    ledger.require(checksum(registry) == preview["batch"].get("registry_digest"), "钱包登记与已校验批次不一致")
    if "dispositions_digest" in preview["batch"] or dispositions is not None:
        ledger.require(dispositions is not None and checksum(dispositions) == preview["batch"].get("dispositions_digest"),
                       "复核说明与已校验批次不一致")
        for row in dispositions["items"]:
            yield dict(ref="review/disposition/"+checksum(row), kind="review_disposition", topic=row["topic_id"], body=row)
    yield dict(ref="review/batch", kind="review_batch", topic="", body=preview["batch"])
    for topic, data in preview["projects"].items():
        yield dict(ref="review/project/"+topic, kind="review_project", topic=topic, body=data)
    for item in preview["issues"]:
        yield dict(ref="review/issue/"+item["issue_id"], kind="review_issue", topic=item["topic_id"], body=item)
    for kind, fields in (("projects", ("wallet", "grant_shannons")),
                         ("recipients", ("address", "from_block", "to_block")),
                         ("advances", ("address", "tx_hash", "index"))):
        for item in registry.get(kind, []):
            keys = ("topic_id", "source", "source_digest", "reviewer") + fields
            body = {key: item[key] for key in keys if key in item}
            yield dict(ref="review/"+kind+"/"+checksum(body), kind="review_"+kind,
                       topic=item["topic_id"], body=body)


def _text(value, required=True):
    if (not isinstance(value, str) or len(value) > 500 or (required and not value.strip())
            or any(ord(c)<32 and c not in "\n\r\t" for c in value)):
        raise Invalid("复核说明或依据无效")
    return value.strip()


def _transition(state, action, reason, evidence):
    if not isinstance(action, str) or action not in (*_ACTIONS, "supplement"):
        raise Invalid("未知复核操作")
    _text(reason)
    _text(evidence, action in {"confirm", "supplement"})
    if action == "supplement":
        return state
    if (state != "open") != (action == "reopen"):
        raise Conflict("请先核对当前结论，已有结论须重新打开后更改")
    return _ACTIONS[action]


def _replay(history, facts):
    queue = {f["body"]["issue_id"]: dict(f["body"], status="open", history=[])
             for f in facts if f["kind"] == "review_issue"}
    for event in history:
        if event["action"] != "review":
            continue
        body = event["body"]
        item = queue.get(body["issue_id"])
        ledger.require(item and item["status"] == body["from_state"], "复核上下文不一致")
        status = _transition(item["status"], body["action"], body["reason"], body["evidence"])
        ledger.require(status == body["to_state"], "复核状态不一致")
        item["status"] = status
        item["history"].append(dict(id=event["id"], actor=event["actor"], **body))
    return queue


def view(conn, topic=""):
    if not isinstance(topic, str) or (topic and not _TOPIC.fullmatch(topic)):
        raise Invalid("无效的项目编号")
    history = ledger.validate(conn)
    facts = ledger.facts(conn) if history else []
    queue = _replay(history, facts)
    batch = next((f["body"] for f in facts if f["kind"] == "review_batch"), None)

    def include(t):
        return not topic or bool(t and payment_guard.round_id(t) == payment_guard.round_id(topic))

    items = [item for item in queue.values() if include(item["topic_id"])]
    projects = {f["topic"]: f["body"] for f in facts if f["kind"] == "review_project" and include(f["topic"])}
    counts = Counter(i["status"] for i in items)
    return dict(state="ready" if batch else "not_imported", revision=history[-1]["id"] if history else "",
                policy=policy(), batch=batch, projects=projects, issues=items,
                counts={k: counts[k] for k in ("open", "disputed", "confirmed")})


def record(store, *, actor, revision, issue_id, action, reason, evidence=""):
    """Append a review and its audit atomically. No original data is edited."""
    if not all(isinstance(s, str) and _HEX.fullmatch(s) for s in (revision, issue_id)):
        raise Invalid("缺少有效的版本或复核编号")
    with store.transaction() as conn:
        history = ledger.validate(conn)
        if not history or history[-1]["id"] != revision:
            raise Conflict("资料有更新，请重载后再复核")
        item = _replay(history, ledger.facts(conn)).get(issue_id)
        if not item:
            raise Invalid("找不到该复核项")
        status = _transition(item["status"], action, reason, evidence)
        body = dict(issue_id=issue_id, action=action, from_state=item["status"], to_state=status,
                    reason=reason.strip(), evidence=evidence.strip())
        new = ledger._append(conn, history, "review", actor, body)
        return dict(revision=new, issue_id=issue_id, status=status, posting_allowed=False)
