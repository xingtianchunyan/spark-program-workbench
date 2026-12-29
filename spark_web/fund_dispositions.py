"""Narrow, evidence-bound exceptions for the historical review projection.

Only offline imports can attach a disposition. Never rewrite archived evidence,
suppress a whole project, or create a disbursement, refund, loss or FX entry.
"""
import re

from . import fund_registry as registry, history_reconciliation as history, ledger_proof
from .storage import checksum


_COMMON = {"kind", "topic_id", "tx_hash", "index", "amount", "asset", "block",
           "source", "source_digest", "reviewer"}
_FIELDS = {"chain_payout": {"recipient"},
           "committee_handled": {"recipient", "handler"},
           "recorded_excess": {"grant_ckb", "basis"}}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _pin(entry, outputs, projects):
    _require(isinstance(entry, dict), "invalid_disposition")
    kind = entry.get("kind")
    _require(isinstance(kind, str) and kind in _FIELDS and set(entry) == _COMMON | _FIELDS[kind],
             "invalid_disposition_fields")
    registry._evidence(entry)
    tx, index = history._txid(entry["tx_hash"]), entry["index"]
    topic = entry["topic_id"]
    _require(tx and history._uint(index, 32) and topic in projects and (tx, index) in outputs,
             "invalid_disposition_target")
    block, sender, cell = outputs[tx, index]
    _require(history._uint(entry["block"]) and entry["block"] == block
             and cell["asset"] == entry["asset"] and cell["amount"] == entry["amount"],
             "disposition_output_changed")
    if "recipient" in entry:
        _require(sender == projects[topic]["wallet"] and
                 history._address(entry["recipient"]) == cell["address"], "disposition_role_mismatch")
    return (tx, index), cell


def _remove_usdi(unassigned, cell):
    # Move just this output out of the unknown bucket, including its token capacity.
    for name, decimals, part in (("usdi", 6, ledger_proof._units(cell["amount"], 6)),
                                 ("token_capacity_ckb", 8, cell["capacity"])):
        total = ledger_proof._units(unassigned[name], decimals)
        _require(total >= part, "invalid_unassigned_total")
        unassigned[name] = history._decimal(total - part, decimals)
    unassigned["count"] -= 1


def _excess(project, entry, paid_outputs, trigger):
    # Reproduce the recorded subset on its own. A new payment or historical
    # backfill may move the first excess, including within the same block.
    grant = ledger_proof._units(entry["grant_ckb"], 8)
    _require(project["grant_ckb"] == entry["grant_ckb"], "historical_grant_changed")
    _require(isinstance(entry["basis"], list), "invalid_excess_basis")
    keys = set()
    for ref in entry["basis"]:
        _require(isinstance(ref, dict) and set(ref) == {"tx_hash", "index"}
                 and history._uint(ref["index"], 32), "invalid_excess_payment")
        key = history._txid(ref["tx_hash"]), ref["index"]
        _require(key in paid_outputs and key not in keys, "invalid_excess_payment")
        keys.add(key)
    totals = {"paid": 0, "advances": 0}
    first_excess = None
    for key in sorted(keys, key=lambda k: (paid_outputs[k][0], *k)):
        _, category, amount = paid_outputs[key]
        totals[category] += amount
        if sum(totals.values()) > grant and first_excess is None:
            first_excess = key
    _require(trigger == first_excess, "missing_historical_excess")
    return dict(grant_ckb=entry["grant_ckb"], paid_ckb=history._decimal(totals["paid"], 8),
                advances_ckb=history._decimal(totals["advances"], 8),
                excess_ckb=history._decimal(sum(totals.values()) - grant, 8),
                current=keys == paid_outputs.keys())


def apply(capture, registration, audit, mapped, document, basis):
    """Enrich a fresh, validated projection. Inputs and original alerts are immutable."""
    _require(isinstance(document, dict) and set(document) == {"schema", "items"}
             and document["schema"] == "spark.fund-dispositions.v1" and isinstance(document["items"], list),
             "invalid_dispositions")
    outputs = registry._outputs(capture)
    _, _, periods, payees, _ = registry._registry(registration, audit["wallets"])
    payees.update(history._address(a) for a in capture["recipients"])
    referenced = {(r["tx_hash"], r["index"]) for r in audit["references"]["rows"]
                  if r["kind"] == "receipt" and r["comparison"] == "same_value"}
    all_receipts = {(history._txid(r["tx_hash"]), r["index"]) for r in capture.get("references", [])
                    if r["kind"] == "receipt"}

    def identity(alert):
        return alert["topic_id"], alert["tx_hash"], alert["index"], alert["code"]

    alerts = {identity(i) for i in mapped["issues"]}
    observed, archived = set(), set()
    for entry in document["items"]:
        key, cell = _pin(entry, outputs, mapped["projects"])
        _require(key not in observed, "duplicate_disposition")
        observed.add(key)
        kind, topic = entry["kind"], entry["topic_id"]
        project = mapped["projects"][topic]
        note = dict(kind=kind, tx_hash=key[0], index=key[1], block=entry["block"],
                    asset=cell["asset"], amount=cell["amount"], evidence_ref=checksum(entry))
        if kind == "chain_payout":
            # The registry already includes the paid output exactly once.
            _require(key in referenced and registry._payee(periods, project["wallet"], entry["block"])
                     == cell["address"], "unverified_chain_payment")
        elif kind == "committee_handled":
            target = (topic, *key, "unassigned_outflow")
            _require(target in alerts and cell["asset"] == "USDI" and cell["address"] not in payees
                     and key not in all_receipts, "not_unassigned_historical_token")
            _require(isinstance(entry["handler"], str)
                     and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", entry["handler"]), "invalid_handler")
            note.update(handler=entry["handler"], attribution="committee_statement",
                        conversion_verified=False)
            _remove_usdi(project["unassigned"], cell)
            archived.add(target)
        else:
            target = (topic, *key, "exceeds_grant")
            note.update(_excess(project, entry, basis.get(topic, {}), key))
            if note["current"]:
                _require(target in alerts, "missing_historical_excess")
                archived.add(target)
        project.setdefault("historical_facts", []).append(note)
    for project in mapped["projects"].values():
        project.get("historical_facts", []).sort(key=lambda n: (n["block"], n["tx_hash"], n["index"]))
    mapped["issues"] = [i for i in mapped["issues"] if identity(i) not in archived]
    return dict(dispositions_digest=checksum(document), historical_facts=len(observed),
                archived_alerts=len(archived))
