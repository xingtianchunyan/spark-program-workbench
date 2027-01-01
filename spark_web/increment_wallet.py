"""T43. Local per-wallet checkpoints for source_chain's already collected CKB records.

An output is an observation, never an approval, proof of ownership or a payment
instruction. No RPC, address discovery or private address registry is used here.
"""
from . import chain, evidence_increment as inc, evidence_store, history_reconciliation as history
from .increment_sources import _batch, derive
from .storage import checksum


_SCOPE = ("receipts", "closure")
_BASE = "https://mainnet-api.explorer.nervos.org/api/v1/"


def _collect(address, ledger, upper, retained):
    """Reject an incomplete or misbound wallet before advancing its collection cursor."""
    if (ledger["schema"] != "spark.public-chain.v1" or ledger["network"] != "ckb"
            or not history._uint(upper) or not upper):
        raise ValueError("missing CKB mainnet observation boundary")
    account = ledger["wallets"][address]
    ids, observed = account["hashes"], account["observed"]
    role = "treasury_seed" if address == chain.MAIN_WALLET_ADDRESS else "multisig_candidate"
    if (account["role"] != role or account["verified"] is not True
            or account["url"] != _BASE + "addresses/" + address
            or not isinstance(ids, list) or not ids or len(set(ids)) != len(ids)
            or type(account["expected"]) is not int or type(observed["total"]) is not int
            or account["expected"] != len(ids) or observed["total"] != len(ids)
            or not {"capacity", "live_cells", "usdi"} <= observed.keys()):
        raise ValueError("incomplete wallet index")
    rows, participants, outputs = {}, set(), {}
    for tx in sorted(ids):
        row = ledger["transactions"][tx]
        if (not tx or history._txid(tx) != tx or row["network"] != "ckb" or row["tx_hash"] != tx
                or row["url"] != _BASE + "transactions/" + tx or row["status"] != "matched_offline"
                or row["issues"] != [] or type(row["unverified_inputs"]) is not int
                or row["unverified_inputs"] != 0 or not history._uint(row["block"])
                or not 0 < row["block"] <= upper or not row["inputs"] or not row["outputs"]
                or not isinstance(row["next_transactions"], dict)):
            raise ValueError("incomplete, late or mismatched transaction")
        owners = {cell["address"] for cell in row["inputs"] + row["outputs"]}
        if address not in owners:
            raise ValueError("unrelated wallet transaction")
        participants.update(owners)
        for cell in row["inputs"]:
            if cell["address"] == address and cell["tx_hash"] not in ids:
                raise ValueError("missing funding transaction")
        for index, cell in enumerate(row["outputs"]):
            if type(cell["index"]) is not int or cell["index"] != index:
                raise ValueError("incomplete output index")
            ref = evidence_store.source_key("chain", "ckb", tx, str(index), cell["asset"])
            outputs[ref] = checksum(cell)
        rows[tx] = row
    # A complete history may grow. Previously checked outputs cannot silently
    # disappear or be rewritten, even if the new totals happen to agree.
    if not retained.items() <= outputs.items():
        raise ValueError("prior outputs missing or inconsistent")
    projects = (participants & ledger["wallets"].keys()) - {chain.MAIN_WALLET_ADDRESS}
    version = checksum([account, rows, sorted(projects)])
    return version, rows, projects, outputs


def _verify(address, account, rows, projects):
    # Reuse the canonical audit. Its input format derives CKB solely from
    # shannons, whilst the collector's result also includes a decimal display.
    raw = []
    for row in rows.values():
        tx = dict(row)
        for part in ("inputs", "outputs"):
            tx[part] = [{k: v for k, v in c.items() if not (k == "amount" and c["asset"] == "CKB")}
                        for c in row[part]]
        raw.append(tx)
    audit = history.reconcile(raw, chain.MAIN_WALLET_ADDRESS, projects, ())
    if audit["issues"] or len(audit["transactions"]) != len(rows):
        raise ValueError("transaction history mismatch")
    spent = {}
    for tx in audit["transactions"]:
        record = rows[tx["tx_hash"]]
        if any(tx[k] != record[k] for k in ("inputs", "outputs", "source")):
            raise ValueError("mismatched cell or transfer kind")
        for item in tx["inputs"]:
            spent[history._ref(item)] = tx["tx_hash"]
    for tx, row in rows.items():
        for cell in row["outputs"]:
            index = cell["index"]
            if (cell["address"] == address
                    and row["next_transactions"].get(str(index)) != spent.get((tx, index))):
                raise ValueError("wallet spend mismatch")
    observed = dict(account["observed"], hashes=account["hashes"])
    history._wallets(rows, {address}, {address: observed}, spent)


def wallet(journal, address, ledger, sequence, at, *, clock=None):
    """An unavailable wallet stays pending without suppressing independent wallets."""
    if history._address(address) != address:
        raise ValueError("expected a canonical mainnet address")
    key = "ckb/" + checksum(address)
    retained = journal.rows("chain", key)
    cursor = journal.read("chain", key).cursor
    upper = ledger.get("block_ceiling") if isinstance(ledger, dict) else None
    if cursor is not None and history._uint(upper) and upper < int(cursor):
        raise ValueError("chain height requires an explicit recovery on rollback")
    try:
        version, rows, projects, outputs = _collect(address, ledger, upper, retained)
    except (KeyError, AttributeError, ValueError, TypeError, OverflowError):
        failure = inc.Failure("collect", _SCOPE, key)
        return journal.observe(_batch(journal, "chain", key, sequence, at, cursor or "0", None, failure=failure))

    def verify():
        _verify(address, ledger["wallets"][address], rows, projects)
        return outputs

    batch = _batch(journal, "chain", key, sequence, at, str(upper), version)
    return derive(journal, batch, verify, affected=_SCOPE, clock=clock)
