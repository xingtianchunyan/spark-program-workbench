"""Offline wallet attribution. No writes, payment instructions or network calls.

A trusted reviewer supplies source references and digests separately from the
chain capture. Their authenticity cannot be inferred from a transaction alone.
Only a reviewed project wallet and an applicable payee lock (or a verified
first-payment outpoint) identify direct payments. Advances are always separate.
"""
from collections import Counter, defaultdict
import re

from . import history_reconciliation as history, ledger_proof, payment_guard


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _evidence(record):
    _require(isinstance(record, dict), "invalid_entry")
    topic = record.get("topic_id")
    _require(isinstance(topic, str) and re.fullmatch("[1-9][0-9]{0,17}", topic), "invalid_topic")
    digest = record.get("source_digest")
    _require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest)
             and all(isinstance(record.get(k), str) and record[k].strip()
                     for k in ("reviewer", "source")), "missing_review_evidence")
    return payment_guard.round_id(topic)


def _registry(registry, wallets):
    _require(isinstance(registry, dict) and "projects" in registry
             and set(registry) <= {"projects", "recipients", "advances"}
             and all(isinstance(v, list) for v in registry.values()), "invalid_registry")
    groups, projects, grants = {}, {}, {}
    for entry in registry["projects"]:
        group = _evidence(entry)
        wallet = history._address(entry.get("wallet"))
        _require(wallet in wallets and wallets[wallet]["role"] == "project", "unknown_project_wallet")
        _require(wallet not in projects and group not in groups, "conflicting_project")
        groups[group] = wallet
        projects[wallet] = entry["topic_id"]
        if "grant_shannons" in entry:
            units = entry["grant_shannons"]
            _require(history._uint(units) and units, "invalid_grant")
            grants[wallet] = units

    periods = defaultdict(list)
    payees = set()
    for entry in registry.get("recipients", []):
        group = _evidence(entry)
        address = history._address(entry.get("address"))
        _require(group in groups and address not in wallets, "invalid_recipient_role")
        start, end = entry.get("from_block"), entry.get("to_block")
        _require(history._uint(start) and "to_block" in entry
                 and (end is None or history._uint(end) and end >= start), "invalid_period")
        periods[groups[group]].append((start, 2**64-1 if end is None else end, address))
        payees.add(address)
    for intervals in periods.values():
        intervals.sort()
        _require(all(a[1] < b[0] for a, b in zip(intervals, intervals[1:])), "overlapping_periods")
    return groups, projects, periods, payees, grants


def _outputs(capture):
    """Extract canonical outpoints from the exact capture verified by audit_capture."""
    rows = {}
    for tx in capture["transactions"]:
        sender = history._address(tx["inputs"][0]["address"])
        for raw in tx["outputs"]:
            cell = history._cell(raw)
            key = history._txid(tx["tx_hash"]), cell["index"]
            rows[key] = tx["block"], sender, cell
    return rows


def _payee(periods, wallet, block):
    return next((addr for start, end, addr in periods.get(wallet, ()) if start <= block <= end), None)


def _assignments(audit, rows, registry, groups, projects, periods, payees, grants):
    first, advances, rounds, seen = {}, {}, set(), set()
    for claim in audit["first_payments"]:
        wallet, group = claim["wallet"], payment_guard.round_id(claim["topic_id"])
        _require(group not in rounds and wallet not in seen, "conflicting_claims")
        rounds.add(group)
        seen.add(wallet)
        if wallet not in projects and group not in groups:
            continue
        _require(groups.get(group) == wallet, "conflicting_claim_wallet")
        key = claim["tx_hash"], claim["index"]
        active = _payee(periods, wallet, rows[key][0])
        _require(not active or active == claim["recipient"], "conflicting_claim_recipient")
        _require(grants.setdefault(wallet, claim["grant_shannons"]) == claim["grant_shannons"],
                 "conflicting_grant")
        first[key] = wallet
    for entry in registry.get("advances", []):
        group = _evidence(entry)
        payer = history._address(entry.get("address"))
        tx, index = history._txid(entry.get("tx_hash")), entry.get("index")
        _require(group in groups and history._uint(index, 32) and (tx, index) in rows,
                 "unknown_advance")
        key = tx, index
        _require(key not in advances, "duplicate_advance")
        block, sender, cell = rows[key]
        wallet = groups[group]
        _require(sender == payer and payer not in audit["wallets"] and payer not in payees
                 and cell["address"] == _payee(periods, wallet, block), "invalid_advance")
        advances[key] = wallet
    return first, advances


def _amounts(counts):
    return dict(count=counts["count"], ckb=history._decimal(counts["CKB"], 8),
                usdi=history._decimal(counts["USDI"], history._PLACES["USDI"]),
                token_capacity_ckb=history._decimal(counts["token_capacity"], 8))


def _add(counts, cell):
    counts["count"] += 1
    counts[cell["asset"]] += history._units(cell)
    if cell["asset"] == "USDI":
        counts["token_capacity"] += cell["capacity"]


def project(capture, registry, audit, *, payout_basis=None):
    """Project already audited observations into reviewed rounds without posting.

    The caller supplies the internally generated audit, never a client report.
    A digest protects against accidentally pairing it with a different capture.
    Source numbers and account holder identities are not included in projections.
    """
    _require(audit.get("evidence_digest") == ledger_proof.bundle_digest(capture), "capture_changed")
    wallets = audit["wallets"]
    groups, projects, periods, payees, grants = _registry(registry, wallets)
    payees.update(history._address(a) for a in capture["recipients"])
    rows = _outputs(capture)
    first, advances = _assignments(audit, rows, registry, groups, projects, periods, payees, grants)
    totals = {wallet: defaultdict(Counter) for wallet in projects}
    warnings, paid, seen, excess = {}, set(), set(), set()
    unknown = {a for a, detail in wallets.items() if detail["role"] == "project"} - projects.keys()
    transactions = {history._txid(t["tx_hash"]): t for t in capture["transactions"]}
    references = capture.get("references", [])
    archived = {(history._txid(r["tx_hash"]), r["index"], r["block"])
                for r in references if r["kind"] == "receipt"}

    def warn(code, wallet, key):
        tx, index = key
        topic = projects.get(wallet, "")
        if index is None:
            data = transactions[tx]
            detail = dict(block=data["block"], asset="CKB", amount=history._decimal(data["fee_shannons"], 8))
        else:
            block, _, cell = rows[key]
            detail = dict(block=block, asset=cell["asset"], amount=cell["amount"])
        warnings[(topic, tx, -1 if index is None else index, code)] = dict(
            topic_id=topic, code=code, tx_hash=tx, index=index, detail=detail)

    for key in sorted(rows, key=lambda k: (rows[k][0], *k)):
        block, sender, cell = rows[key]
        target = cell["address"]
        if target in unknown:
            warn("unregistered_wallet", target, key)
            unknown.remove(target)
        if sender not in wallets and target in wallets and wallets[target]["role"] == "project":
            warn("external_deposit", target, key)
        if key in advances:
            wallet, category = advances[key], "advances"
        elif sender in projects and target not in wallets:
            wallet = sender
            if key not in first and target != _payee(periods, wallet, block):
                _add(totals[wallet]["unassigned"], cell)
                continue
            category = "paid"
        else:
            continue
        if payout_basis is not None and cell["asset"] == "CKB":
            payout_basis.setdefault(projects[wallet], {})[key] = (block, category, cell["capacity"])
        paid.add(key)
        _add(totals[wallet][category], cell)
        # The missing item is an old index entry, never a missing payment.
        # When the outpoint exists, amount mismatches are reviewed separately.
        if references and (*key, block) not in archived:
            warn("missing_history_reference", wallet, key)
        # Only exact repeats in the same block are candidates. Never remove
        # one or equate equal instalments at different milestones.
        candidate = wallet, block, target, cell["asset"], history._units(cell)
        if candidate in seen:
            warn("possible_duplicate", wallet, key)
        seen.add(candidate)
        if wallet in grants and wallet not in excess:
            cumulative = totals[wallet]["paid"]["CKB"] + totals[wallet]["advances"]["CKB"]
            if cumulative > grants[wallet]:
                warn("exceeds_grant", wallet, key)
                excess.add(wallet)

    for alert in audit["alerts"]:
        key = alert["tx_hash"], alert["index"]
        if alert["code"] == "unassigned_outflow" and key in paid:
            continue
        warn(alert["code"], alert["wallet"], key)

    results = {}
    for wallet, topic in sorted(projects.items(), key=lambda item: item[1]):
        data, grant = wallets[wallet], grants.get(wallet)
        flows = data["flows"]
        reserve = None
        if grant and flows["funding_in"]["ckb"] != "0":
            funded = ledger_proof._units(flows["funding_in"]["ckb"], 8)
            reserve = history._decimal(max(0, funded - grant), 8)
        results[topic] = dict(
            wallet=wallet, round_id=payment_guard.round_id(topic), balance_ckb=data["capacity_ckb"],
            grant_ckb=history._decimal(grant, 8) if grant else None, reserve_ckb=reserve,
            fees_ckb=data["fees_ckb"], funding=dict(flows["funding_in"]),
            refund=dict(flows["refund_out"]), external_deposits=dict(flows["external_in"]),
            change=dict(flows["change"]), paid=_amounts(totals[wallet]["paid"]),
            advances=_amounts(totals[wallet]["advances"]), unassigned=_amounts(totals[wallet]["unassigned"]))
    return dict(projects=results, issues=[warnings[k] for k in sorted(warnings)])
