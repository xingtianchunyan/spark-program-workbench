"""Read-only classification of normalized CKB mainnet explorer observations.

Inputs must already carry the full address, amount, capacity, transaction and
output index of the cell being spent. The low-level classifier accepts normalized labels.
The strict audit also checks the observed USDI script and raw units. A match is an observation, never a ledger posting,
a decision, proof of ownership, or confirmation that a refund was requested.
"""
from collections import Counter, defaultdict, deque
import re

from . import chain, ledger_proof
from .fund_ledger import is_rounding


_KINDS = ("funding", "refund", "inter_project", "payout", "external", "change")
# Fixed-point only. Preserve the supplied token precision without inferring a
# contract, conversion rate, or on-chain token decimal configuration.
_PLACES = {"CKB": 8, "USDI": 38}
_ONE_CKB = 10**8
_FLOWS = ("funding_in", "funding_out", "refund_in", "refund_out",
          "inter_project_in", "inter_project_out", "external_in", "external_out",
          "payout_out", "change")


def _check(ok, code):
    if not ok:
        raise ValueError(code)


def _uint(value, bits=64):
    return type(value) is int and 0 <= value < 1 << bits


def _txid(value):
    if (isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{64}", value)
            and int(value, 16)):
        return value.lower()
    return None


def _address(value):
    try:
        return ledger_proof.canonical_address("mainnet", value)
    except (ValueError, chain.ChainError):
        raise ValueError("invalid_address") from None


def _register(treasury, wallets, recipients):
    main = _address(treasury)
    projects = {_address(a) for a in wallets}
    people = {_address(a) for a in recipients}
    _check(main not in projects | people and not projects & people, "overlapping_roles")
    multisig = {chain.decode_address(chain.MAIN_WALLET_ADDRESS)["code_hash"], chain.SHORT_CODE_HASHES[1][0]}
    _check(all(chain.decode_address(a)["code_hash"] in multisig for a in projects), "invalid_multisig")
    return main, projects, people


def _decimal(units, places):
    whole, fraction = divmod(units, 10 ** places)
    return f"{whole}.{fraction:0{places}d}".rstrip("0").rstrip(".")


def _units(cell):
    if cell["asset"] == "CKB":
        return cell["capacity"]
    whole, _, fraction = cell["amount"].partition(".")
    return int(whole + fraction.ljust(_PLACES["USDI"], "0"))


def _cell(item, *, spent=False):
    _check(isinstance(item, dict), "invalid_cell")
    capacity, index = item.get("capacity"), item.get("index")
    _check(_uint(capacity) and capacity, "invalid_capacity")
    _check(_uint(index, 32), "invalid_index")
    asset = item.get("asset", "CKB")
    _check(asset in ("CKB", "USDI"), "unsupported_asset")
    if asset == "CKB":
        _check("amount" not in item, "ambiguous_amount")
        amount = _decimal(capacity, 8)
    else:
        amount = item.get("amount")
        _check(isinstance(amount, str) and
               re.fullmatch(r"(?:0|[1-9][0-9]{0,38})(?:\.[0-9]{1,38})?", amount), "invalid_token_amount")
        if "." in amount:
            amount = amount.rstrip("0").rstrip(".")
    cell = dict(address=_address(item.get("address")), index=index, asset=asset,
                amount=amount, capacity=capacity)
    if spent:
        cell["tx_hash"] = _txid(item.get("tx_hash"))
        _check(cell["tx_hash"], "invalid_input_ref")
    return cell


def _ref(cell):
    return cell["tx_hash"], cell["index"]


def _normalize(raw, tx):
    _check(raw.get("network") == "ckb", "wrong_network")
    block, fee = raw.get("block"), raw.get("fee_shannons")
    _check(_uint(block) and block, "invalid_block")
    _check(_uint(fee), "invalid_fee")
    for field in ("inputs", "outputs"):
        _check(isinstance(raw.get(field), list) and raw[field], "missing_" + field)
    inputs = sorted((_cell(c, spent=True) for c in raw["inputs"]), key=_ref)
    outputs = sorted((_cell(c) for c in raw["outputs"]), key=lambda c: c["index"])
    _check(len({_ref(i) for i in inputs}) == len(inputs), "duplicate_input")
    _check(all(i["tx_hash"] != tx for i in inputs), "self_reference")
    _check(all(i == c["index"] for i, c in enumerate(outputs)), "incomplete_outputs")
    incoming = sum(c["capacity"] for c in inputs)
    outgoing = sum(c["capacity"] for c in outputs)
    _check(incoming < 1 << 64 and incoming == outgoing + fee, "capacity_mismatch")
    _check(sum(_units(i) for i in inputs if i["asset"] == "USDI") ==
           sum(_units(o) for o in outputs if o["asset"] == "USDI"), "token_mismatch")
    senders = {i["address"] for i in inputs}
    return dict(network="ckb", tx_hash=tx, block=block, fee_shannons=fee,
                inputs=inputs, outputs=outputs, source=next(iter(senders)) if len(senders) == 1 else None)


def _direction(source, target, main, projects, people):
    if source == target:
        return "change"
    if source == main and target in projects:
        return "funding"
    if source in projects:
        if target == main:
            return "refund"
        if target in projects:
            return "inter_project"
        if target in people:
            return "payout"
    return "external"


def _collect(transactions):
    """Retain valid outpoint references even if a row later fails amount validation."""
    variants, issues = defaultdict(list), defaultdict(set)
    spent = defaultdict(set)
    unidentified = duplicates = 0
    for raw in transactions:
        tx = _txid(raw.get("tx_hash")) if isinstance(raw, dict) else None
        if not tx or raw.get("network") != "ckb":
            unidentified += 1
            continue
        inputs = raw.get("inputs")
        for cell in inputs if isinstance(inputs, list) else ():
            if isinstance(cell, dict) and _txid(cell.get("tx_hash")) and _uint(cell.get("index"), 32):
                spent[(_txid(cell["tx_hash"]), cell["index"])].add(tx)
        try:
            row = _normalize(raw, tx)
        except ValueError as error:
            issues[tx].add(str(error))
            continue
        if row in variants[tx]:
            duplicates += 1
        else:
            variants[tx].append(row)
    rows = {}
    for tx, group in variants.items():
        if len(group) == 1:
            rows[tx] = group[0]
        else:
            issues[tx].add("conflicting_copies")
    for spenders in spent.values():
        if len(spenders) > 1:
            for tx in spenders:
                issues[tx].add("reused_input")
    for tx in issues:
        # Never present an arbitrary variant when two records disagree.
        rows.setdefault(tx, dict(network="ckb", tx_hash=tx, block=None, fee_shannons=None,
                                 source=None, inputs=[], outputs=[]))
    return rows, issues, duplicates, unidentified


def _cross_check(rows, issues):
    """Check captured parents, including same-block dependencies, without recursion."""
    pending, children = {}, defaultdict(set)
    for tx, row in rows.items():
        pending[tx] = set()
        row["unverified_inputs"] = 0
        for cell in row["inputs"]:
            parent, pos = _ref(cell)
            if parent not in rows:
                row["unverified_inputs"] += 1
                continue
            pending[tx].add(parent)
            children[parent].add(tx)
            ref = rows[parent]
            if ref["block"] is None:
                issues[tx].add("invalid_parent")
            elif (ref["block"] > row["block"] or pos >= len(ref["outputs"]) or
                  dict(ref["outputs"][pos], tx_hash=parent) != cell):
                issues[tx].add("parent_mismatch")
    ready = deque(tx for tx in pending if not pending[tx])
    while ready:
        parent = ready.popleft()
        for child in children[parent]:
            if issues.get(parent):
                issues[child].add("invalid_parent")
            pending[child].remove(parent)
            if not pending[child]:
                ready.append(child)
    for tx, parents in pending.items():
        if parents:
            issues[tx].add("cyclic_dependency")


def reconcile(transactions, treasury, wallets, recipients):
    """Return deterministic, JSON-safe observations without changing the inputs.

    Complete hashes identify transactions, and each input references a prior
    (hash, output index). Missing parents outside the supplied set are counted.
    Contradictions inside the set, missing fields and mixed inputs quarantine
    a row. Only matched rows contribute to totals and fees. A token cell's
    capacity is never a CKB payment. A recipient match is global to the
    supplied list and does not associate a specific recipient with a project.
    """
    roles = _register(treasury, wallets, recipients)
    rows, errors, duplicates, unidentified = _collect(transactions)
    _cross_check(rows, errors)
    totals = {kind: Counter() for kind in _KINDS}
    fees = 0
    issues = {"unidentified_or_non_ckb"} if unidentified else set()
    results = sorted(rows.values(), key=lambda r: (r["block"] is None, r["block"], r["tx_hash"]))
    for row in results:
        tx = row["tx_hash"]
        if row["inputs"] and row["source"] is None:
            errors[tx].add("mixed_sources")
        row["issues"] = sorted(errors[tx])
        issues.update(errors[tx])
        row["status"] = "needs_review" if row["issues"] else "matched_offline"
        if not row["issues"]:
            fees += row["fee_shannons"]
        for cell in row["outputs"]:
            if row["issues"]:
                cell["kind"] = "ambiguous"
            else:
                kind = _direction(row["source"], cell["address"], *roles)
                cell["kind"] = kind
                totals[kind][cell["asset"]] += _units(cell)
    return dict(transactions=results, fee_shannons=fees, duplicates=duplicates,
                unidentified=unidentified, issues=sorted(issues),
                totals={kind: {asset: _decimal(counts[asset], places)
                               for asset, places in _PLACES.items()} for kind, counts in totals.items()})


def _boundary(rows, previous, tracked):
    """Require the observed parent cell even for transactions outside the address history."""
    remaining = {}
    for entry in previous:
        _check(isinstance(entry, dict) and entry.get("network") == "ckb", "wrong_parent_network")
        block = entry.get("block")
        cell = _cell(entry, spent=True)
        ref = _ref(cell)
        _check(_uint(block) and block and ref not in remaining and ref[0] not in rows,
               "invalid_previous_output")
        # An external parent owned by a tracked wallet would leave a gap in its history.
        _check(cell["address"] not in tracked, "missing_wallet_transaction")
        remaining[ref] = block, cell
    spent = set()
    for row in rows.values():
        for cell in row["inputs"]:
            ref = _ref(cell)
            spent.add(ref)
            if ref[0] not in rows:
                observed = remaining.pop(ref, None)
                _check(observed and observed[0] <= row["block"] and observed[1] == cell,
                       "previous_output_mismatch")
    _check(not remaining, "unused_previous_output")
    return spent


def _wallets(rows, tracked, observed, spent):
    """Compare complete address lists, not just a net balance or a transaction count."""
    seen = defaultdict(set)
    balances, units, live = Counter(), Counter(), Counter()
    for tx, row in rows.items():
        seen[row["source"]].add(tx)
        for cell in row["outputs"]:
            addr = cell["address"]
            seen[addr].add(tx)
            if (tx, cell["index"]) not in spent:
                balances[addr] += cell["capacity"]
                live[addr] += 1
                if cell["asset"] == "USDI":
                    units[addr] += _units(cell)
    _check(isinstance(observed, dict) and set(observed) == tracked, "wallet_coverage")
    verified = {}
    for addr in sorted(tracked):
        item = observed[addr]
        _check(isinstance(item, dict) and isinstance(item.get("hashes"), list), "missing_history")
        ids = item["hashes"]
        _check(ids and len(ids) == len(seen[addr]) and all(_txid(h) for h in ids)
               and {_txid(h) for h in ids} == seen[addr], "history_mismatch")
        _check(_uint(item.get("capacity")) and item["capacity"] == balances[addr], "balance_mismatch")
        if "live_cells" in item:
            _check(_uint(item["live_cells"]) and item["live_cells"] == live[addr], "cell_count_mismatch")
        token = _decimal(units[addr], _PLACES["USDI"])
        if "usdi" in item:
            _check(token == item["usdi"], "token_balance_mismatch")
        verified[addr] = dict(transaction_count=len(ids), capacity_ckb=_decimal(balances[addr], 8),
                              live_cells=live[addr], usdi=token)
    return verified


def _claims(rows, claims, treasury, projects, people):
    """A grant's first disbursement must spend its own designated funding outpoint."""
    results, used, topics = [], set(), set()
    for claim in claims:
        _check(isinstance(claim, dict), "invalid_claim")
        tx, parent = _txid(claim.get("tx_hash")), _txid(claim.get("funding_tx"))
        expected, grant = claim.get("expected_shannons"), claim.get("grant_shannons")
        topic = claim.get("topic_id")
        _check(isinstance(topic, str) and re.fullmatch("[1-9][0-9]*", topic)
               and topic not in topics and tx not in used, "duplicate_or_invalid_claim")
        _check(_uint(expected) and _uint(grant) and 0 < expected <= grant, "invalid_grant")
        address, recipient = _address(claim.get("wallet")), _address(claim.get("recipient"))
        _check(address in projects and recipient in people and tx in rows and parent in rows,
               "unknown_claim")
        row, funding = rows[tx], rows[parent]
        _check(funding["source"] == treasury and row["source"] == address and
               len(row["inputs"]) == 1 and _ref(row["inputs"][0]) == (parent, 0) and
               row["inputs"][0]["asset"] == "CKB", "funding_mismatch")
        payout = row["outputs"][0]
        _check(payout["address"] == recipient and payout["asset"] == "CKB" and
               all(o["kind"] == "change" for o in row["outputs"][1:]), "recipient_mismatch")
        used.add(tx)
        topics.add(topic)
        actual = payout["capacity"]
        # Compare the disclosed amount independently of the chain fee. Even
        # integer rounding cannot increase a project's total authorization.
        rounding = actual <= grant and is_rounding(expected, actual)
        issues = []
        if actual != expected and not rounding:
            issues.append("amount_difference")
        if actual > grant:
            issues.append("exceeds_grant")
        funded = row["inputs"][0]["capacity"]
        results.append(dict(topic_id=topic, wallet=address, recipient=recipient, tx_hash=tx, index=0,
                            funding_tx=parent, funding_shannons=funded, reserve_shannons=max(0, funded-grant),
                            grant_shannons=grant, expected_shannons=expected, paid_shannons=actual,
                            difference_shannons=actual-expected, fee_shannons=row["fee_shannons"],
                            rounding=rounding, issues=issues))
    return sorted(results, key=lambda c: c["topic_id"])


def _wallet_flows(rows, balances, main, claims, fee_warning):
    """Recompute each wallet from its actual flows and reconcile with live cells.

    Only the exact claimed outpoint links an observed first payment to a project.
    A matching address alone, or one or more references, cannot create a payout.
    Change is a memorandum item. Fees apply once to the sender of the transaction.
    """
    flows = {addr: defaultdict(Counter) for addr in balances}
    fees, alerts, codes = Counter(), [], defaultdict(set)
    claimed = {(c["tx_hash"], c["index"]): c for c in claims}

    def record(addr, key, cell):
        counts = flows[addr][key]
        counts["count"] += 1
        counts[cell["asset"]] += _units(cell)
        if cell["asset"] == "USDI":
            counts["token_capacity"] += cell["capacity"]

    def warn(code, addr, tx, index=None):
        alerts.append(dict(code=code, wallet=addr, tx_hash=tx, index=index))
        codes[addr].add(code)

    for tx, row in rows.items():
        source = row["source"]
        if source in flows:
            fees[source] += row["fee_shannons"]
            if row["fee_shannons"] >= fee_warning:
                warn("high_fee", source, tx)
        for cell in row["outputs"]:
            recipient, kind, index = cell["address"], cell["kind"], cell["index"]
            if kind == "change":
                if source in flows:
                    record(source, "change", cell)
                continue
            if source in flows:
                claim = claimed.get((tx, index))
                if claim:
                    for issue in claim["issues"]:
                        warn(issue, source, tx, index)
                elif kind in ("payout", "external"):
                    kind = "external"
                    warn("unassigned_outflow", source, tx, index)
                record(source, kind + "_out", cell)
            if recipient in flows:
                record(recipient, kind + "_in", cell)

    for addr, wallet in balances.items():
        ledger, net = {}, Counter()
        for key in _FLOWS:
            values = flows[addr][key]
            ledger[key] = dict(count=values["count"], ckb=_decimal(values["CKB"], 8),
                               usdi=_decimal(values["USDI"], _PLACES["USDI"]),
                               token_capacity_ckb=_decimal(values["token_capacity"], 8))
            if key.endswith("_in"):
                net.update(values)
            elif key.endswith("_out"):
                net.subtract(values)
        capacity = net["CKB"] + net["token_capacity"] - fees[addr]
        _check(capacity >= 0 and _decimal(capacity, 8) == wallet["capacity_ckb"] and
               net["USDI"] >= 0 and _decimal(net["USDI"], _PLACES["USDI"]) == wallet["usdi"],
               "wallet_flow_mismatch")
        wallet.update(role="treasury" if addr == main else "project", flows=ledger,
                      fees_ckb=_decimal(fees[addr], 8), alerts=sorted(codes[addr]))
    return alerts


# Fingerprint of the six-decimal USDI cells observed for this specific history.
# Do not identify an asset from a ticker, a capacity or a similar script alone.
_USDI_TYPE = {
    "code_hash": "0xbfa35a9c38a676682b65ade8f02be164d48632281477e36f8dc2f41f79e56bfc",
    "hash_type": "type",
    "args": "0xd591ebdc69626647e056e13345fd830c8b876bb06aa07ba610479eb77153ea9f",
}


def _verify_output(raw):
    cell = _cell(raw)
    if cell["asset"] == "CKB":
        _check(raw.get("type") is None and raw.get("data", "0x") == "0x", "unexpected_asset")
        return
    data = raw.get("data")
    _check(raw.get("type") == _USDI_TYPE and isinstance(data, str)
           and re.fullmatch(r"0x[0-9a-fA-F]{32}", data), "unexpected_token")
    units = int.from_bytes(bytes.fromhex(data[2:]), "little")
    _check(cell["amount"] == _decimal(units, 6), "raw_token_amount_mismatch")


def _reference_check(refs, rows, main, projects):
    """Compare source lines individually. A row never creates a new transfer.

    'usage' records only identify a transaction. Do not guess the recipient
    if there is more than one non-change output. Historic receipts, in
    contrast, must specify the exact index and block.
    """
    _check(isinstance(refs, list), "invalid_references")
    results, summary = [], defaultdict(Counter)
    repeat = Counter()
    keys = set()
    for ref in refs:
        _check(isinstance(ref, dict), "invalid_reference")
        key, kind = ref.get("id"), ref.get("kind")
        _check(isinstance(key, str) and re.fullmatch("[a-zA-Z0-9_-]{1,64}", key)
               and key not in keys, "reference_id")
        keys.add(key)
        _check(kind in ("receipt", "treasury", "usage"), "reference_kind")
        tx = _txid(ref.get("tx_hash"))
        _check(tx and ref.get("network") == "ckb", "invalid_reference_network")
        row = rows.get(tx)
        wanted = ref.get("direction")
        if kind == "receipt":
            _check(_uint(ref.get("block")) and ref["block"] and _uint(ref.get("index"), 32),
                   "incomplete_receipt")
        if kind == "treasury":
            _check(wanted in ("deposit", "withdrawal"), "unknown_direction")
        repeat[kind, tx] += 1
        item = dict(id=key, kind=kind, tx_hash=tx, comparison="missing_transaction")
        if row:
            if kind == "receipt":
                candidates = [c for c in row["outputs"] if c["index"] == ref["index"]]
            else:
                candidates = [c for c in row["outputs"] if c["kind"] != "change"]
            status = "ambiguous_output"
            if len(candidates) == 1:
                cell = candidates[0]
                direction = ("deposit" if cell["address"] == main and row["source"] != main
                             else "withdrawal" if row["source"] == main and cell["address"] != main
                             else "other")
                item.update(index=cell["index"], amount=cell["amount"], asset=cell["asset"],
                            treasury_direction=direction, from_project=row["source"] in projects,
                            to_treasury=cell["address"] == main)
                amount = ref.get("amount")
                if cell["kind"] == "change":
                    status = "change_output"
                elif kind == "receipt" and ref["block"] != row["block"]:
                    status = "block_difference"
                elif kind == "treasury" and direction != wanted:
                    status = "direction_difference"
                elif not isinstance(amount, str) or not re.fullmatch("[0-9]{1,39}([.][0-9]{1,38})?", amount):
                    status = "missing_or_invalid_amount"
                elif ref.get("asset") != cell["asset"]:
                    status = "asset_difference"
                else:
                    whole, _, frac = amount.partition(".")
                    value = (str(int(whole)) + "." + frac.rstrip("0")).rstrip(".")
                    status = "same_value" if cell["amount"] == value else "amount_difference"
            item["comparison"] = status
        summary[kind][item["comparison"]] += 1
        results.append(item)
    for item in results:
        item["references_for_transaction"] = repeat[item["kind"], item["tx_hash"]]
    return dict(counts={key: dict(cnt) for key, cnt in summary.items()},
                rows=sorted(results, key=lambda r: r["id"]))


def audit_capture(capture):
    """Validate one offline snapshot. Fail closed on incomplete or inconsistent evidence.

    Read-only evidence preview, never an instruction to pay. Address and history
    observations must come from the caller, separately from the transaction list.
    """
    _check(isinstance(capture, dict) and capture.get("schema") == "spark.ckb-history.v1",
           "unknown_schema")
    for key in ("wallets", "recipients", "transactions", "previous_outputs", "claims"):
        _check(isinstance(capture.get(key), list), "missing_" + key)
    roles = _register(capture.get("treasury"), capture["wallets"], capture["recipients"])
    main, projects, people = roles
    _check(main == _address(chain.MAIN_WALLET_ADDRESS), "wrong_treasury")
    _check(len(projects) == len(capture["wallets"]), "duplicate_wallet")
    report = reconcile(capture["transactions"], main, projects, people)
    _check(not report["issues"] and not report["duplicates"], "inconsistent_transactions")
    rows = {row["tx_hash"]: row for row in report["transactions"]}
    tracked = projects | {main}
    spent = _boundary(rows, capture["previous_outputs"], tracked)
    for raw in capture["transactions"]:
        # Normalized spending records may omit script bytes. When present they
        # must agree with the independently checked parent output.
        for cell in raw["inputs"]:
            if "type" in cell or "data" in cell:
                _verify_output(cell)
        for out in raw["outputs"]:
            _verify_output(out)
    for out in capture["previous_outputs"]:
        _verify_output(out)
    balances = _wallets(rows, tracked, capture.get("observations"), spent)
    claims = _claims(rows, capture["claims"], *roles)
    refs = _reference_check(capture.get("references", []), rows, main, projects)
    # One whole CKB is a configurable review threshold, not a network limit.
    fee_warning = capture.get("fee_warning_shannons", _ONE_CKB)
    _check(_uint(fee_warning) and fee_warning, "invalid_fee_warning")
    alerts = _wallet_flows(rows, balances, main, claims, fee_warning)
    return dict(references=refs, schema=capture["schema"], evidence_digest=ledger_proof.bundle_digest(capture),
                transactions=len(rows), inputs=len(spent), previous_outputs=len(capture["previous_outputs"]),
                outputs=sum(len(r["outputs"]) for r in rows.values()), wallets=balances,
                first_payments=claims, refunds=report["totals"]["refund"],
                alerts=alerts, fee_warning_shannons=fee_warning,
                first_payment_roundings=sum(c["rounding"] for c in claims),
                first_payment_discrepancies=sum(bool(c["issues"]) for c in claims),
                reference_differences=sum(r["comparison"] != "same_value" for r in refs["rows"]),
                posting_allowed=False)
