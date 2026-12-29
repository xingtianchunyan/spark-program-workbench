"""Read-only comparison of two complete, independently audited CKB captures.

A higher observed block is only a cut in the supplied sample, not a verified
chain tip. Neither address attribution nor authority to post is inferred.
"""
from . import history_reconciliation as history, ledger_proof, payment_guard


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _index(capture):
    audit = history.audit_capture(capture)
    recipients = {history._address(a) for a in capture["recipients"]}
    _require(len(recipients) == len(capture["recipients"]), "duplicate_recipient")
    txs = {}
    for raw in capture["transactions"]:
        tx = history._txid(raw["tx_hash"])
        # Use the same normalized locks, input outpoints and indexed outputs as
        # the audit. Do not compare direction labels derived from role lists.
        txs[tx] = history._normalize(raw, tx)

    # An external transaction can fund several cells. They must be from one
    # block even when its complete transaction is not available yet.
    parents = {}
    for cell in capture["previous_outputs"]:
        tx, block = history._txid(cell["tx_hash"]), cell["block"]
        _require(parents.setdefault(tx, block) == block, "inconsistent_parent_block")

    claims = {c["topic_id"]: c for c in audit["first_payments"]}
    _require(len({c["wallet"] for c in claims.values()}) == len(claims)
             and len({payment_guard.round_id(t) for t in claims}) == len(claims),
             "conflicting_first_payment")
    references = {r["id"]: ledger_proof.bundle_digest(dict(r, tx_hash=r["tx_hash"].lower()))
                  for r in capture.get("references", [])}
    return audit, txs, parents, recipients, claims, references


def _additions(old, new, kind):
    _require(old.keys() <= new.keys(), "missing_" + kind)
    _require(all(new[k] == v for k, v in old.items()), "changed_" + kind)
    return sorted(new.keys() - old.keys())


def _delta(before, after, places):
    """Both amounts are already audited. Subtract fixed-point integers."""
    def units(amount):
        whole, _, fraction = amount.partition(".")
        return int(whole + fraction.ljust(places, "0"))

    change = units(after) - units(before)
    return ("-" if change < 0 else "") + history._decimal(abs(change), places)


def _wallet_changes(previous, current):
    changes = {}
    for address, wallet in current.items():
        old = previous.get(address)
        if old and old["transaction_count"] == wallet["transaction_count"]:
            continue

        def diff(key, places=8):
            return _delta(old[key], wallet[key], places) if old else None

        # Capacity includes token cells. It must not be displayed as a payout.
        # A newly tracked wallet has no independently established start balance.
        changes[address] = dict(
            role=wallet["role"], capacity_ckb=wallet["capacity_ckb"], usdi=wallet["usdi"],
            capacity_delta_ckb=diff("capacity_ckb"), usdi_delta=diff("usdi", 6),
            fees_delta_ckb=diff("fees_ckb"))
    return changes


def compare_captures(previous, current):
    """Accept additive evidence only. Raise ValueError rather than a partial diff.

    'advanced' denotes additional transactions above the previous maximum block.
    'backfill' covers previously unobserved transactions at or below it. 'mixed'
    includes both. Changed enrollment or added claims/references without new
    transactions are 'evidence_only'. Digests identify the supplied files' JSON
    contents and can differ on reordering even when the state is 'unchanged'.
    """
    old, before, parents, people, claims, refs = _index(previous)
    new, after, boundary, recipients, new_claims, new_refs = _index(current)
    _require(old["fee_warning_shannons"] == new["fee_warning_shannons"], "changed_fee_threshold")
    _require(people <= recipients, "missing_recipient")
    _require(old["wallets"].keys() <= new["wallets"].keys(), "missing_wallet")
    for addr, prior in previous["observations"].items():
        _require(all(k in current["observations"][addr] for k in ("usdi", "live_cells") if k in prior),
                 "missing_observation")
    added = _additions(before, after, "transaction")
    # Unchanged spending transactions pin every boundary outpoint and its
    # contents. The strict audit checks those against the new full parent or
    # external cell. The parent height must be pinned separately.
    for tx, block in parents.items():
        now = after[tx]["block"] if tx in after else boundary.get(tx)
        _require(now == block, "changed_parent_block")

    additions = dict(added_wallets=sorted(new["wallets"].keys() - old["wallets"].keys()),
                     added_recipients=sorted(recipients - people),
                     added_claims=_additions(claims, new_claims, "claim"),
                     added_references=_additions(refs, new_refs, "reference"))
    cutoff = max(tx["block"] for tx in before.values())
    advanced = [tx for tx in added if after[tx]["block"] > cutoff]
    backfill = [tx for tx in added if after[tx]["block"] <= cutoff]
    if advanced:
        state = "mixed" if backfill else "advanced"
    elif backfill:
        state = "backfill"
    else:
        state = "evidence_only" if any(additions.values()) else "unchanged"
    return dict(state=state, previous_digest=old["evidence_digest"], current_digest=new["evidence_digest"],
                previous_max_block=cutoff, current_max_block=max(tx["block"] for tx in after.values()),
                new_transactions=advanced, backfilled_transactions=backfill, **additions,
                wallet_changes=_wallet_changes(old["wallets"], new["wallets"]), posting_allowed=False)
