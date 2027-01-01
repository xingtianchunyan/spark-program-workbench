"""Offline-oriented discovery of public CKB treasury flows from address histories.

The configured treasury is an explicit seed, not proof of its real-world owner.
An observed multisig is a *candidate*. Never crawl individual payees, assume
ownership from a reused address, post a payment or infer a formal approval.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import re

from spark_web import chain, history_reconciliation as history


BASE = "https://mainnet-api.explorer.nervos.org/api/v1/"
TIP = BASE + "blocks?page=1&page_size=1"
TREASURY = history._address(chain.MAIN_WALLET_ADDRESS)
MULTISIG = {chain.decode_address(TREASURY)["code_hash"], chain.SHORT_CODE_HASHES[1][0]}
USDI = "0x7f3fba3fb8d6e000176f7e1ae22e8cd02841dec6a8341dc69aeef46387a20664"
_BAD = (ValueError, IndexError, KeyError, TypeError, AttributeError)


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _integer(value):
    _require(type(value) in (int, str) and re.fullmatch(r"0|[1-9][0-9]{0,38}", str(value)), "integer")
    return int(value)


def _hash(value):
    _require(value and history._txid(value) == value, "hash")
    return value


def _is_multi(address):
    return chain.decode_address(address)["code_hash"] in MULTISIG


def _check_counts(row):
    for kind in ("display_inputs", "display_outputs"):
        if kind + "_count" in row:
            _require(len(row[kind]) == _integer(row[kind + "_count"]), "truncated_cells")


def _index(fetch, wallet, limit):
    """The total applies to one stable sequence. Never advance past an omitted page."""
    hashes, issues, candidates = {}, [], defaultdict(list)
    total = None
    timestamps = {}
    page = 1
    while True:
        url = BASE + f"address_transactions/{wallet}?page={page}&page_size=50"
        if page > limit:
            issues.append(dict(code="page_limit", url=url))
            break
        try:
            reply = fetch(url)
            meta, rows = reply["meta"], reply["data"]
            count, size, pages = (_integer(meta[k]) for k in ("total", "page_size", "total_pages"))
            if total is None:
                total = count
            _require(size == 50 and (count + 49) // 50 == pages and total == count, "unstable_pages")
            _require(isinstance(rows, list) and len(rows) == min(size, count - (page-1)*size), "page_length")
            for item in rows:
                row = item["attributes"]
                tx = _hash(row["transaction_hash"])
                _require(tx not in hashes, "duplicate_hash")
                hashes[tx] = _integer(row["block_number"])
                if "block_timestamp" in row:
                    timestamps[tx] = _integer(row["block_timestamp"])
                _check_counts(row)
                if wallet == TREASURY:
                    inputs = {history._address(i["address_hash"]) for i in row["display_inputs"]}
                    if inputs == {TREASURY}:
                        for out in row["display_outputs"]:
                            target = history._address(out["address_hash"])
                            if target != TREASURY and _is_multi(target):
                                candidates[target].append(dict(tx_hash=tx, index=_integer(out["cell_index"])))
            if page >= pages:
                break
            page += 1
        except _BAD:
            issues.append(dict(code="invalid_or_missing_page", url=url))
            break
    return dict(hashes=hashes, timestamps=timestamps, total=total, issues=issues, candidates=candidates)


def _cell(item, tx=None):
    owner = history._address(item["address_hash"])
    raw = dict(address=owner, capacity=_integer(item["capacity"]), index=_integer(item["cell_index"]))
    parent = _hash(item["generated_tx_hash"])
    if tx is None:
        raw["tx_hash"] = parent
    else:
        _require(parent == tx, "incorrect_output_transaction")
    if item["cell_type"] == "normal":
        _require(item["type_script"] in (None, ""), "unexpected_type")
    else:
        token = item["extra_info"]
        _require(item["cell_type"] == "xudt_compatible" and item["type_script"] == history._USDI_TYPE
                 and item.get("xudt_compatible_info", token) == token and token["type_hash"] == USDI
                 and token["symbol"] == "USDI" and token["decimal"] == "6", "unsupported_asset")
        amount = _integer(token["amount"])
        _require(amount < 1 << 128, "token_overflow")
        raw.update(asset="USDI", amount=history._decimal(amount, 6))
    return raw


def _committed(data, tx, ceiling):
    row = data["data"]["attributes"]
    _require(row["transaction_hash"] == tx and row["tx_status"] == "committed"
             and 0 < _integer(row["block_number"]) <= ceiling, "unconfirmed_or_late_transaction")
    return row


def _transaction(data, tx, ceiling):
    row = _committed(data, tx, ceiling)
    _check_counts(row)
    inputs = [_cell(i) for i in row["display_inputs"]]
    outputs = [_cell(i, tx) for i in row["display_outputs"]]
    return dict(network="ckb", tx_hash=tx, block=_integer(row["block_number"]),
                fee_shannons=_integer(row["transaction_fee"]), inputs=inputs, outputs=outputs)


def _account(data, wallet):
    _require(len(data["data"]) == 1, "ambiguous_address")
    row = data["data"][0]["attributes"]
    _require(history._address(row["address_hash"]) == wallet, "address_mismatch")
    tokens = row["udt_accounts"]
    _require(isinstance(tokens, list) and len(tokens) <= 1, "unknown_balance")
    usdi = "0"
    if tokens:
        token = tokens[0]
        _require(token["type_hash"] == USDI and token["symbol"] == "USDI" and str(token["decimal"]) == "6",
                 "unknown_balance")
        usdi = history._decimal(_integer(token["amount"]), 6)
    return dict(capacity=_integer(row["balance"]), live_cells=_integer(row["live_cells_count"]),
                total=_integer(row["transactions_count"]), usdi=usdi)


def _batch(fetch, urls, workers):
    def load(url):
        try:
            return fetch(url)
        except ValueError:
            return None
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(zip(urls, pool.map(load, urls)))


def _discover(fetch, roots, max_pages, max_wallets, max_transactions, workers):
    treasury = _index(fetch, TREASURY, max_pages)
    additional = set()
    issues = []
    for root in roots:
        try:
            addr = history._address(root)
            _require(_is_multi(addr), "not_multisig")
            if addr != TREASURY:
                additional.add(addr)
        except _BAD:
            issues.append(dict(code="invalid_multisig_seed"))
    candidates = sorted(treasury["candidates"])
    candidates.extend(sorted(additional.difference(candidates)))
    if len(candidates) >= max_wallets:
        issues.append(dict(code="wallet_limit", omitted=candidates[max_wallets-1:]))
    wallets = [TREASURY] + candidates[:max_wallets-1]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pages = {TREASURY: treasury}
        pages.update(zip(wallets[1:], pool.map(lambda w: _index(fetch, w, max_pages), wallets[1:])))
    for page in pages.values():
        issues.extend(page["issues"])
    ids = sorted({tx for page in pages.values() for tx in page["hashes"]})
    if len(ids) > max_transactions:
        issues.append(dict(code="transaction_limit", omitted=ids[max_transactions:]))
    return pages, ids[:max_transactions], issues


def _downloads(fetch, ids, workers):
    names = {BASE + "transactions/" + tx: tx for tx in sorted(ids)}
    return {names[url]: data for url, data in _batch(fetch, names, workers).items()}


def _scan(fetch, roots, max_pages, max_wallets, max_transactions, workers):
    pages, ids, issues = _discover(fetch, roots, max_pages, max_wallets, max_transactions, workers)
    accounts = _batch(fetch, [BASE + "addresses/" + w for w in pages], workers)
    data = _downloads(fetch, ids, workers)
    parents = set()
    for tx in ids:
        try:
            for item in data[tx]["data"]["attributes"]["display_inputs"]:
                parents.add(_hash(item["generated_tx_hash"]))
        except _BAD:
            # The transaction parser reports the precise source for unusable data.
            continue
    external = sorted(parents - data.keys())
    if len(external) > max_transactions:
        issues.append(dict(code="parent_limit", omitted=external[max_transactions:]))
    data.update(_downloads(fetch, external[:max_transactions], workers))
    return pages, ids, accounts, data, issues


def _parse_transactions(ids, data, ceiling, pages, issues):
    parsed = []
    for tx in ids:
        try:
            parsed.append(_transaction(data[tx], tx, ceiling))
        except _BAD:
            issues.append(dict(code="invalid_or_missing_transaction", tx_hash=tx, url=BASE+"transactions/"+tx))
    # Never use a stored payee registry for discovery. External flows remain
    # unassigned even when the same address occurs in several project histories.
    audit = history.reconcile(parsed, TREASURY, set(pages)-{TREASURY}, ())
    rows = {row["tx_hash"]: row for row in audit["transactions"]}
    for tx, row in rows.items():
        row["url"] = BASE + "transactions/" + tx
        # Never substitute indexing time, local time or a forum date for block time.
        raw_time = data[tx]["data"]["attributes"].get("block_timestamp")
        if raw_time is not None:
            try:
                millis = _integer(raw_time)
                _require(1_000_000_000_000 <= millis < 253402272000000, "invalid_timestamp")
                row["block_timestamp_ms"] = millis
                row["beijing_date"] = chain.beijing_date(millis // 1000)
            except _BAD:
                row["issues"].append("invalid_timestamp")
        for cell in row["inputs"]:
            parent, idx = cell["tx_hash"], cell["index"]
            try:
                earlier = _committed(data[parent], parent, row["block"])
                out = earlier["display_outputs"][idx]
                _require(out["consumed_tx_hash"] == tx and
                         dict(history._cell(_cell(out, parent)), tx_hash=parent) == cell, "previous_output")
            except _BAD:
                row["issues"].append("invalid_or_missing_parent")
                issues.append(dict(code="invalid_or_missing_parent", tx_hash=tx, parent=parent,
                                   index=idx, url=BASE+"transactions/"+parent))
        if row["issues"]:
            row["status"] = "needs_review"
            for cell in row["outputs"]:
                cell["kind"] = "ambiguous"
            issues.append(dict(code="transaction_review", tx_hash=tx, reasons=sorted(set(row["issues"]))))
        else:
            row["unverified_inputs"] = 0
            # Only transaction pointers, never a query for an external owner's history.
            row["next_transactions"] = {
                str(c["cell_index"]): history._txid(c["consumed_tx_hash"]) for c in
                data[tx]["data"]["attributes"]["display_outputs"]
                if c.get("consumed_tx_hash") and history._txid(c["consumed_tx_hash"])
            }
    return rows


def _verify_wallets(pages, rows, accounts, data, issues):
    touched, live = defaultdict(set), defaultdict(list)
    spend_mismatch = set()
    spent = {(i["tx_hash"], i["index"]): tx for tx, row in rows.items() for i in row["inputs"]}
    discovered = defaultdict(list)
    for tx in pages[TREASURY]["hashes"]:
        row = rows.get(tx)
        if row and row["source"] == TREASURY:
            for out in row["outputs"]:
                target = out["address"]
                if target != TREASURY and _is_multi(target):
                    discovered[target].append(dict(tx_hash=tx, index=out["index"]))
    if discovered != pages[TREASURY]["candidates"]:
        spend_mismatch.add(TREASURY)
        issues.append(dict(code="treasury_index_mismatch",
                           missing_wallets=sorted(discovered.keys()-pages.keys())))
    for tx, row in rows.items():
        for item in row["inputs"]:
            touched[item["address"]].add(tx)
        for item in row["outputs"]:
            address = item["address"]
            touched[address].add(tx)
            if address in pages:
                ref = (tx, item["index"])
                original = data[tx]["data"]["attributes"]["display_outputs"][item["index"]]
                consumer = original.get("consumed_tx_hash")
                if consumer == "" and original.get("status") == "live":
                    consumer = None
                state = "dead" if ref in spent else "live"
                if consumer != spent.get(ref) or original.get("status", state) != state:
                    spend_mismatch.add(address)
                    issues.append(dict(code="spend_history_mismatch", tx_hash=tx, index=item["index"]))
                if ref not in spent:
                    live[address].append(item)
    wallets = {}
    for wallet, page in pages.items():
        cells = live[wallet]
        capacity = sum(item["capacity"] for item in cells)
        units = sum(history._units(item) for item in cells if item["asset"] == "USDI")
        token = history._decimal(units, history._PLACES["USDI"])
        account_url = BASE + "addresses/" + wallet
        record = wallets[wallet] = dict(
            role="treasury_seed" if wallet == TREASURY else "multisig_candidate",
            discovery=pages[TREASURY]["candidates"].get(wallet, []),
            hashes=sorted(page["hashes"]), expected=page["total"], url=account_url,
            verified=False, observed=None)
        try:
            observation = record["observed"] = _account(accounts[account_url], wallet)
        except _BAD:
            issues.append(dict(code="invalid_or_missing_balance", url=account_url))
            continue
        errors = []
        if (wallet in spend_mismatch or page["issues"] or not page["hashes"]
                or observation["total"] != page["total"] or
                touched[wallet] != set(page["hashes"]) or
                any(tx not in rows or rows[tx]["block"] != h or rows[tx]["issues"]
                    for tx, h in page["hashes"].items())):
            errors.append("history_mismatch")
        if any(rows.get(tx, {}).get("block_timestamp_ms") != ms
               for tx, ms in page["timestamps"].items()):
            errors.append("block_time_mismatch")
        if (observation["capacity"], observation["live_cells"], observation["usdi"]) != (capacity, len(cells), token):
            errors.append("balance_mismatch")
        if errors:
            issues.append(dict(code="wallet_review", wallet=wallet, reasons=errors))
        else:
            record["verified"] = True
    return wallets


def collect(fetch, roots=(), *, max_pages=32, max_wallets=100, max_transactions=1000, workers=1):
    """Pin the ceiling before discovery. A later transfer invalidates the batch.

    The Explorer address pages do not offer historical snapshots. Check page
    cardinality, exact transaction membership, block heights, parent outpoints,
    live cell counts and balances independently. Missing pages are never zeros.
    Pass only explicitly disclosed multisigs as additional seeds.
    """
    for n in (max_pages, max_wallets, max_transactions, workers):
        _require(type(n) is int and n > 0, "positive limits required")
    _require(workers <= 4, "worker limit")
    result = dict(schema="spark.public-chain.v1", network="ckb", block_ceiling=None,
                  transactions={}, wallets={}, issues=[], posting_allowed=False, summary=dict(complete_within_scope=False))
    try:
        ceiling = _integer(fetch(TIP)["data"][0]["attributes"]["number"])
        _require(ceiling > 0, "tip")
    except _BAD:
        result["issues"].append(dict(code="missing_block_ceiling", url=TIP))
        return result
    result["block_ceiling"] = ceiling
    pages, ids, accounts, data, issues = _scan(fetch, roots, max_pages, max_wallets, max_transactions, workers)
    rows = _parse_transactions(ids, data, ceiling, pages, issues)
    wallets = _verify_wallets(pages, rows, accounts, data, issues)
    # Only cross-checked histories may be used to derive aggregate wallet flows.
    if not issues:
        try:
            balances = {w: dict(capacity_ckb=history._decimal(r["observed"]["capacity"], 8),
                                usdi=r["observed"]["usdi"]) for w, r in wallets.items()}
            history._wallet_flows(rows, balances, TREASURY, [], 10**8)
            for w, item in balances.items():
                wallets[w].update({k: item[k] for k in ("flows", "fees_ckb", "alerts")})
        except ValueError:
            issues.append(dict(code="wallet_flow_mismatch"))
    result.update(transactions=rows, wallets=wallets, issues=issues, summary=dict(
        wallets=len(wallets), verified_wallets=sum(w["verified"] for w in wallets.values()),
        indexed_transactions=len({tx for p in pages.values() for tx in p["hashes"]}),
        transactions=len(rows), external_parents=len(data)-len(ids),
        inputs=sum(len(row["inputs"]) for row in rows.values()),
        outputs=sum(len(row["outputs"]) for row in rows.values()),
        complete_within_scope=not issues))
    return result


def compare_history(result, capture):
    """Join only after discovery. Preserve missing, extra and differing transactions."""
    history.audit_capture(capture)
    old = {t["tx_hash"]: history._normalize(t, t["tx_hash"]) for t in capture["transactions"]}
    rows = result["transactions"]
    extra = result.get("forum_links", {})
    direct, context = extra.get("linked_only", {}), extra.get("context_only", {})
    observed = {**rows, **direct, **context}
    _require(len(observed) == len(rows)+len(direct)+len(context), "overlapping_scope")
    changed, unverified = [], []
    for tx in sorted(old.keys() & observed.keys()):
        row = observed[tx]
        if row["issues"] or (tx in context and not row.get("paths")):
            unverified.append(tx)
        elif (any(old[tx][k] != row[k] for k in ("inputs", "block", "fee_shannons", "source"))
              or old[tx]["outputs"] != [{k: v for k, v in c.items() if k != "kind"} for c in row["outputs"]]):
            changed.append(tx)
    wallets = {history._address(w) for w in capture["wallets"]} | {TREASURY}
    matched = (old.keys() & observed.keys()) - set(changed) - set(unverified)
    return dict(only_archive=sorted(old.keys()-rows.keys()), only_public=sorted(rows.keys()-old.keys()),
                changed=changed, unverified=unverified, incomplete=bool(result["issues"] or extra.get("issues")),
                identical=len(matched & rows.keys()), identical_all=len(matched),
                matched_via_forum=len(matched & direct.keys()), matched_via_context=len(matched & context.keys()),
                without_public_support=sorted(old.keys()-matched), only_context=sorted(context.keys()-old.keys()),
                only_forum=sorted(direct.keys()-old.keys()),
                wallets_only_archive=sorted(wallets-result["wallets"].keys()),
                wallets_only_public=sorted(result["wallets"].keys()-wallets))


def verify_links(fetch, hashes, result, *, workers=1, limit=500):
    """Supplement independent address histories from explicit public transaction links.

    No recipient history is crawled. Do not add private advances, unknown transfers
    or other linked transactions to the treasury accounting scope.
    """
    _require(type(workers) is int and 1 <= workers <= 4 and type(limit) is int and limit > 0, "limits")
    ids = {_hash(h) for h in hashes}
    indexed = sorted(ids & result["transactions"].keys())
    extra = sorted(ids - set(indexed))
    issues = []
    if len(extra) > limit:
        issues.append(dict(code="link_limit", omitted=extra[limit:]))
    if result.get("block_ceiling") is None:
        return dict(in_address_index=indexed, linked_only={}, context_only={},
                    issues=[dict(code="missing_block_ceiling")],
                    posting_allowed=False)
    selected = extra[:limit]
    rows, data = _linked_rows(fetch, result, selected, workers, limit, issues)
    context = _connections(fetch, result, rows, data, workers, limit-len(selected), issues)
    return dict(in_address_index=indexed, linked_only=rows, context_only=context, issues=issues,
                posting_allowed=False)


def _linked_rows(fetch, result, selected, workers, limit, issues):
    data = _downloads(fetch, selected, workers)
    previous = set()
    for tx in selected:
        try:
            row = _committed(data[tx], tx, result["block_ceiling"])
            previous.update(_hash(i["generated_tx_hash"]) for i in row["display_inputs"])
        except _BAD:
            continue
    parents = sorted(previous - data.keys())
    if len(parents) > limit:
        issues.append(dict(code="parent_limit", omitted=parents[limit:]))
    data.update(_downloads(fetch, parents[:limit], workers))
    rows = _parse_transactions(selected, data, result["block_ceiling"], result["wallets"], issues)
    return rows, data


def _connections(fetch, result, linked, data, workers, limit, issues):
    """Two bounded joins, both requiring public evidence on *both* sides.

    A referenced advance may spend a parent funded by a transaction spending
    a known wallet-history output. A sibling output of its parent may then
    share a spending transaction with that same funding link. Read only these
    intersections, never enumerate arbitrary descendants of a payee.
    """
    scope = result["transactions"]
    consumed = {h for row in scope.values() if not row["issues"]
                for h in row.get("next_transactions", {}).values()}
    known = set(scope) | set(linked)
    paths = defaultdict(list)
    siblings = defaultdict(set)
    for tx, row in linked.items():
        if row["issues"]:
            continue
        for cell in row["inputs"]:
            parent = cell["tx_hash"]
            if parent in known:
                continue
            try:
                evidence = _committed(data[parent], parent, row["block"])
                for prev in evidence["display_inputs"]:
                    h = _hash(prev["generated_tx_hash"])
                    if h in consumed - known:
                        paths[h].append(dict(linked=tx, parent=parent, index=_integer(prev["cell_index"])))
                for out in evidence["display_outputs"]:
                    if out.get("consumed_tx_hash"):
                        siblings[tx].add((_hash(out["consumed_tx_hash"]), parent, _integer(out["cell_index"])))
            except _BAD:
                issues.append(dict(code="incomplete_context", tx_hash=tx, parent=parent))

    def resolve(paths, remaining):
        ids = sorted(paths)
        if len(ids) > remaining:
            issues.append(dict(code="context_limit", omitted=ids[remaining:]))
        rows, _ = _linked_rows(fetch, result, ids[:remaining], workers, limit, issues)
        for h, row in rows.items():
            row["paths"] = paths[h]
        return rows

    first = resolve(paths, limit)
    following = defaultdict(list)
    for h, row in first.items():
        if row["issues"]:
            continue
        for path in paths[h]:
            tx = path["linked"]
            if row["next_transactions"].get(str(path["index"])) != path["parent"] or not any(
                    i["tx_hash"] in scope and scope[i["tx_hash"]].get("next_transactions", {}).get(str(i["index"])) == h
                    for i in row["inputs"]):
                issues.append(dict(code="context_path_mismatch", tx_hash=h))
                row["status"] = "needs_review"
                row["issues"].append("context_path_mismatch")
                continue
            for child, parent, idx in sorted(siblings[tx]):
                if child in row["next_transactions"].values() and child not in known and child not in paths:
                    following[child].append(dict(linked=tx, bridge=h, parent=parent, index=idx))
    second = resolve(following, max(0, limit-len(paths)))
    for h, row in second.items():
        inputs = {(c["tx_hash"], c["index"]) for c in row["inputs"]}
        for path in row["paths"]:
            if ((path["parent"], path["index"]) not in inputs or not any(
                    p == path["bridge"] and first[p]["next_transactions"].get(str(i)) == h
                    for p, i in inputs)):
                issues.append(dict(code="context_path_mismatch", tx_hash=h))
                row["status"] = "needs_review"
                row["issues"].append("context_path_mismatch")
    return {**first, **second}


def verify_usdt(raw, tx):
    """Parse one public Ethereum receipt page, never a wallet-wide assertion.

    Only the known Ethereum USDT contract and Transfer signature qualify.
    Fail closed when Etherscan changes the page structure.
    """
    _hash(tx)
    text = raw.decode("utf-8")
    contract = "0xdac17f958d2ee523a2206206994597c13d831ec7"
    signature = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

    def one(pattern, block):
        found = re.findall(pattern, block, re.I)
        _require(len(found) == 1, "missing_or_ambiguous_field")
        return found[0].lower()

    _require(one(r"id='spanTxHash'[^>]*>(0x[0-9a-f]{64})</span>", text) == tx, "wrong_receipt")
    _require(one(r"id='data-status'[^>]*>[^<]*<i[^>]*></i>(\w+)</span>", text) == "success",
             "failed_receipt")
    height = _integer(one(r"id='data-blk'>([0-9]+)</span>", text))
    pieces = re.split(r"id='logI_([0-9]+)'", text)
    rows, seen = [], set()
    for index, section in zip(pieces[1::2], pieces[2::2]):
        section = section.split('<div class="tab-pane', 1)[0]
        index = _integer(index)
        _require(index not in seen, "duplicate_log")
        seen.add(index)
        first = re.search(r"data-highlight-target='(0x[0-9a-fA-F]{40})'", section)
        if not first or first[1].lower() != contract or f">{signature}</span>" not in section:
            continue
        sender, recipient = (one(r"id='chunk_decode_[0-9]+_" + key +
                                 r"'[^>]*><a[^>]*data-highlight-target='(0x[0-9a-f]{40})'", section)
                             for key in ("1", "2"))
        value = one(r"id='event_raw_data_[0-9]+'[^>]*>(0x[0-9a-f]{64})</div>", section)
        units = int(value, 16)
        _require(str(units) == one(r"title='value \(uint256\)'>([0-9]+)</span>", section), "event_amount")
        rows.append(dict(format="etherscan_receipt_event_extract", source="https://etherscan.io/tx/"+tx,
                         tx_hash=tx, chain="ethereum", unit="USDT", index=index, block=height, token=contract,
                         topic0=signature, sender=sender, recipient=recipient, raw_data=value,
                         raw_value=str(units), decimals=6, value=history._decimal(units, 6)))
    _require(rows, "no_verified_usdt_event")
    return rows
