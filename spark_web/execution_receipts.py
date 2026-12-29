"""Compare a batch of execution references with observed CKB outputs, offline.

Source documents and independent payer evidence must be reviewed by the
operator. The capture cannot establish the authority or identity of a payer.
No amount from this comparison is added to any project, advance or ledger.
"""
import re

from . import fund_registry as registry_checks, history_reconciliation as history, ledger_proof


_FIELDS = {"receipt_id", "topic_id", "tx_hash", "index", "recipient", "amount_ckb",
           "source", "source_digest", "reviewer"}
_EXTERNAL = {"payer", "payer_source", "payer_source_digest"}


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _check_external(row, sender, wallets, payees, periods, block, recipient):
    _check(set(row) == _FIELDS | _EXTERNAL and sender not in wallets and sender not in payees
           and history._address(row["payer"]) == sender, "invalid_execution_payer")
    registry_checks._evidence(dict(topic_id=row["topic_id"], reviewer=row["reviewer"],
                                   source=row["payer_source"], source_digest=row["payer_source_digest"]))
    _check(row["payer_source_digest"] != row["source_digest"], "independent_payer_evidence_required")
    # A shared beneficiary alone cannot distinguish two concurrent projects
    # when the source is not a project wallet.
    _check(sum(registry_checks._payee(periods, w, block) == recipient for w in periods) == 1,
           "ambiguous_execution_recipient")


def verify(capture, registry, receipts):
    """Verify the entire list or raise ValueError. Uniqueness is per supplied batch."""
    _check(isinstance(receipts, list), "invalid_execution_receipts")
    audit = history.audit_capture(capture)
    wallets = audit["wallets"]
    groups, projects, periods, payees, grants = registry_checks._registry(registry, wallets)
    payees.update(history._address(a) for a in capture["recipients"])
    outputs = registry_checks._outputs(capture)
    _, advances = registry_checks._assignments(
        audit, outputs, registry, groups, projects, periods, payees, grants)
    seen_ids, seen_outputs, matched = set(), set(), []
    for row in receipts:
        _check(isinstance(row, dict) and set(row) in (_FIELDS, _FIELDS | _EXTERNAL),
               "invalid_execution_fields")
        group = registry_checks._evidence(row)
        _check(group in groups, "unregistered_execution_project")
        identifier = row["receipt_id"]
        _check(isinstance(identifier, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", identifier)
               and identifier.lower() not in seen_ids, "invalid_or_duplicate_receipt_id")
        seen_ids.add(identifier.lower())
        tx, index = history._txid(row["tx_hash"]), row["index"]
        key = tx, index
        _check(history._uint(index, 32) and key in outputs, "invalid_execution_output")
        _check(key not in seen_outputs and key not in advances, "reused_execution_output")
        seen_outputs.add(key)
        block, sender, cell = outputs[key]
        wallet = groups[group]
        recipient = history._address(row["recipient"])
        _check(cell["address"] == recipient == registry_checks._payee(periods, wallet, block)
               and recipient != sender, "invalid_execution_recipient")
        _check(cell["asset"] == "CKB" and cell["capacity"] == ledger_proof._units(row["amount_ckb"], 8),
               "execution_amount_mismatch")
        if sender == wallet:
            _check(set(row) == _FIELDS, "unexpected_execution_payer")
        else:
            _check_external(row, sender, wallets, payees, periods, block, recipient)
        matched.append(dict(receipt_id=identifier, topic_id=projects[wallet], tx_hash=tx,
                            index=index, block=block, amount_ckb=cell["amount"],
                            payer_kind="project" if sender == wallet else "external",
                            state="output_verified", posting_allowed=False, payment_authorized=False))
    return matched
