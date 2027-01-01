"""Cross-check archived payout outpoints against local public Explorer responses.

This is an offline audit, never confirmation of a decision or authority to pay.
The index covers the reviewed archive, first payments and explicit supplemental
outpoints. Unattributed wallet movements are not payment evidence.
Only public references and amounts may leave this module.
"""
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple
import hashlib
import re

from spark_web import fund_registry as registry, history_reconciliation as history
from spark_web.grant_history import RECEIPTS
from spark_web.payment_guard import round_id
from spark_web.timeline_funding_history import HISTORY
from spark_web.timeline_payout_history import REPORTS
from tools.reconcile_history import load_object


# Reviewed commitments and receipts have separate roles. Only these specific
# additional outpoints may bypass a missing legacy receipt index entry.
_SUPPLEMENTS = {
    (round_id(topic), entry["tx_hash"], entry["output_index"]):
        (entry["block"], "CKB", entry["amount"])
    for topic, entry in RECEIPTS.items()
}


class _Missing(Exception):
    pass


def _check(condition):
    if not condition:
        raise ValueError("inconsistent evidence")


def _archive():
    for (topic, tx, index), (block, unit, value) in _SUPPLEMENTS.items():
        yield topic, dict(chain="ckb", tx_hash=tx, index=index, block=block, unit=unit, value=value)
    for topic, report in REPORTS.items():
        for payment in report["payments"]:
            yield topic, payment
    for topic, notices in HISTORY.items():
        for notice in notices.values():
            if "chain" in notice:
                result = notice["chain"]
                # A multiple-output total must never be repeated on each output.
                _check(len(result["outputs"]) == 1)
                yield topic, dict(chain="ckb", tx_hash=notice["payment"]["tx_hash"],
                                  index=result["outputs"][0], unit="CKB", value=result["amount"],
                                  block=result["block"], match=True)


def _load(folder, tx):
    _check(history._txid(tx) == tx and tx)
    path = folder / (tx + ".json")
    if not path.exists() and not path.is_symlink():
        raise _Missing
    return load_object(path)


def _explorer(folder, tx):
    row = _load(folder, tx)["data"]["attributes"]
    _check(row["transaction_hash"] == tx and row["tx_status"] == "committed")
    _check(re.fullmatch("[1-9][0-9]{0,18}", row["block_number"]))
    outputs = row["display_outputs"]
    _check(isinstance(outputs, list) and outputs)
    for index, cell in enumerate(outputs):
        _check(cell["generated_tx_hash"] == tx and cell["cell_index"] == str(index))
    return row


def _cell(cell, original):
    _check(history._address(cell["address_hash"]) == original["address"])
    _check(cell["capacity"] == str(original["capacity"]))
    if original["asset"] == "CKB":
        _check(cell["cell_type"] == "normal" and cell["type_script"] in (None, ""))
    else:
        # USDI output capacity is unrelated to the transferred token quantity.
        token = cell["extra_info"]
        _check(original["asset"] == "USDI" and cell["cell_type"] == "xudt_compatible"
               and cell["type_script"] == history._USDI_TYPE
               and cell.get("xudt_compatible_info", token) == token
               and token["type_hash"] == "0x7f3fba3fb8d6e000176f7e1ae22e8cd02841dec6a8341dc69aeef46387a20664"
               and token["symbol"] == "USDI" and token["decimal"] == "6"
               and re.fullmatch("[0-9]{1,39}", token["amount"])
               and history._decimal(int(token["amount"]), 6) == original["amount"])


def _transaction(folder, tx, archived, heights):
    row = _explorer(folder, tx)
    _check(row["block_number"] == str(archived["block"])
           and row["transaction_fee"] == str(archived["fee_shannons"]))
    outputs = row["display_outputs"]
    _check(len(outputs) == len(archived["outputs"]))
    for original in archived["outputs"]:
        _cell(outputs[original["index"]], original)
    # Match the complete set, including change and every spent parent outpoint.
    inputs = {(c["tx_hash"], str(c["index"])): c for c in archived["inputs"]}
    for item in row["display_inputs"]:
        parent, index = item["generated_tx_hash"], item["cell_index"]
        expected = inputs.pop((parent, index))
        _cell(item, expected)
        previous = _explorer(folder, parent)
        previous_cell = previous["display_outputs"][expected["index"]]
        _check(str(heights[parent, expected["index"]]) == previous["block_number"]
               and int(previous["block_number"]) <= archived["block"]
               and previous_cell["consumed_tx_hash"] == tx)
        _cell(previous_cell, expected)
    _check(not inputs)


def _usdt(folder, payment):
    # Historical exception, #9995/49 and #9995/50. Pin both public parties
    # for the one reviewed Etherscan Transfer. No inference from a ticker.
    tx = payment["tx_hash"]
    row = _load(folder, tx)
    parties = (row["sender"].lower() + "/" + row["recipient"].lower()).encode()
    _check(row["format"] == "etherscan_receipt_event_extract"
           and row["source"] == "https://etherscan.io/tx/" + tx
           and row["tx_hash"] == tx and row["chain"] == "ethereum"
           and row["unit"] == payment["unit"] == "USDT"
           and row["index"] == payment["index"] and row["block"] == payment["block"]
           and row["token"].lower() == "0xdac17f958d2ee523a2206206994597c13d831ec7"
           and row["topic0"] == "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
           and hashlib.sha256(parties).hexdigest() == "586fe7426ad75a6ac1554232fcbb523ddae7d7d855b3b0b1c6b45055338e6a8f"
           and row["decimals"] == 6 and re.fullmatch("0x[0-9a-f]{64}", row["raw_data"])
           and str(int(row["raw_data"], 16)) == row["raw_value"]
           and history._decimal(int(row["raw_value"]), 6) == row["value"] == payment["value"])
    return "recipient", "历史 USDT 转账日志与公示收款人一致"


class _Evidence(NamedTuple):
    audit: dict
    groups: dict
    periods: dict
    first: dict
    advances: dict
    transactions: dict
    heights: dict
    references: dict


def _evidence(folder):
    capture = load_object(folder / "capture.json")
    register = load_object(folder / "registry.json")
    audit = history.audit_capture(capture)
    groups, projects, periods, payees, grants = registry._registry(register, audit["wallets"])
    rows = registry._outputs(capture)
    first, advances = registry._assignments(audit, rows, register, groups, projects, periods, payees, grants)
    transactions = {history._txid(t["tx_hash"]): history._normalize(t, history._txid(t["tx_hash"]))
                    for t in capture["transactions"]}
    heights = {(h, item["index"]): tx["block"] for h, tx in transactions.items() for item in tx["outputs"]}
    heights.update({(history._txid(item["tx_hash"]), item["index"]): item["block"]
                    for item in capture["previous_outputs"]})
    references = defaultdict(list)
    for ref in audit["references"]["rows"]:
        if ref["kind"] == "receipt":
            references[ref["tx_hash"], ref.get("index")].append(ref)
    return _Evidence(audit, groups, periods, first, advances, transactions, heights, references)


def _ckb(folder, topic, payment, evidence):
    audit, groups, periods, first, advances, transactions, heights, references = evidence
    tx, index = payment["tx_hash"], payment["index"]
    key = tx, index
    refs = references[key]
    supplement = _SUPPLEMENTS.get((topic, tx, index))
    if supplement:
        _check(supplement == (payment["block"], payment["unit"], payment["value"]))
    if (not refs and key not in first and not supplement) or tx not in transactions or topic not in groups:
        raise _Missing
    _check(not refs or len(refs) == 1 and refs[0]["comparison"] == "same_value")
    archived = transactions[tx]
    _transaction(folder, tx, archived, heights)
    wallet = groups[topic]
    output = archived["outputs"][index]
    _check(archived["block"] == payment["block"] and output["asset"] == payment["unit"]
           and output["amount"] == payment["value"] and output["address"] not in audit["wallets"])
    advance = advances.get(key)
    _check(advance == wallet if advance else archived["source"] == wallet)
    recipient = registry._payee(periods, wallet, archived["block"])
    if supplement:
        _check(not advance and archived["source"] == wallet)
        if not recipient:
            raise _Missing
        _check(recipient == output["address"])
        return "recipient", "补充发放凭证，项目付款与对应区块的收款人一致"
    if key in first:
        _check(first[key] == wallet)
        recipient = output["address"]  # independently checked by audit_capture
    if recipient:
        _check(recipient == output["address"])
        return "recipient", "历史垫付，收款人与输出一致" if advance else "项目付款与对应区块的收款人一致"
    return "payer", "仅核实项目付款方，缺少适用的收款地址依据"


def verify(proof_dir: Path, funds_dir: Path) -> list[dict]:
    """One result per outpoint. Invalid batch inputs cannot establish a denominator."""
    invalid = (KeyError, TypeError, ValueError, IndexError, OSError, AttributeError, RecursionError)
    try:
        _check(not funds_dir.is_symlink() and not proof_dir.is_symlink())
        evidence = _evidence(funds_dir)
        claims = defaultdict(list)
        for topic, payment in _archive():
            key = payment["chain"], payment["tx_hash"], payment["index"]
            claims[key].append((round_id(topic), payment))
        for row in evidence.audit["first_payments"]:
            tx, index = row["tx_hash"], row["index"]
            # A first grant may already have an archived reference.
            key = "ckb", tx, index
            first = dict(tx_hash=tx, index=index, unit="CKB", block=evidence.transactions[tx]["block"],
                         value=history._decimal(row["paid_shannons"], 8))
            duplicate = claims.get(key)
            if duplicate:
                topic, payment = duplicate[0]
                if topic == round_id(row["topic_id"]) and all(payment[k] == v for k, v in first.items()):
                    continue
            claims[key].append((round_id(row["topic_id"]), first))
    except invalid:
        raise ValueError("历史资金批次缺失或无法通过一致性校验") from None

    result = []
    for (chain, tx, index), candidates in sorted(claims.items()):
        topic, payment = candidates[0]
        try:
            _check(len(candidates) == 1)
            if chain == "ethereum":
                status, reason = _usdt(proof_dir, payment)
            else:
                _check(chain == "ckb")
                status, reason = _ckb(proof_dir, topic, payment, evidence)
            value = payment["value"]
        except _Missing:
            status, reason, value = "unknown", "缺少交易、前序输出或历史核对依据", ""
        except invalid:
            status, value = "conflict", ""
            reason = "同一输出重复或归属冲突" if len(candidates) != 1 else "交易、金额、币种或付款关联不一致"
        result.append(dict(topic_id=topic, tx_hash=tx, status=status, reason=reason,
                           output=index, value=value, unit=payment["unit"]))
    return result
