"""Read-only check of a simple CKB transfer to an independently verified applicant."""

from __future__ import annotations

import re

from . import chain


MAX_INPUTS = 16
MAX_OUTPUTS = 64
SHANNONS = 100_000_000
_MULTISIG_CODES = {chain.decode_address(chain.MAIN_WALLET_ADDRESS)["code_hash"],
                   chain.SHORT_CODE_HASHES[1][0]}


def _hash(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", value) or not int(value, 16):
        raise ValueError("无效的交易哈希")
    return value.lower()


def _uint(value) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{1,16}", value):
        raise ValueError("无效的链上数值")
    return int(value, 16)


def _address(value: str) -> str:
    # Compare whole locks, including code_hash and hash_type, across short and full addresses.
    if not isinstance(value, str) or not value.lower().startswith("ckb1"):
        raise ValueError("需要 CKB 主网地址")
    try:
        return chain.encode_address(**chain.decode_address(value))
    except chain.ChainError as exc:
        raise ValueError("无法核实 CKB 主网地址") from exc


def _transaction(rpc, tx_hash: str) -> tuple[dict, int]:
    try:
        result = rpc.get_transaction(tx_hash)
    except AttributeError as exc:
        # ChainRPC.get_transaction expects a JSON object and calls result.get().
        raise ValueError("交易详情格式错误") from exc
    except chain.ChainError as exc:
        if str(exc).startswith("链上找不到交易"):
            raise ValueError("未找到链上交易") from exc
        raise
    if not isinstance(result, dict):
        raise ValueError("缺少交易详情")
    status, tx = result.get("tx_status"), result.get("transaction")
    if not isinstance(status, dict) or status.get("status") != "committed":
        raise ValueError("交易尚未确认")
    if not isinstance(tx, dict) or _hash(tx.get("hash")) != tx_hash:
        raise ValueError("返回的交易哈希不匹配")
    outputs, data = tx.get("outputs"), tx.get("outputs_data")
    if not isinstance(outputs, list) or not outputs or not isinstance(data, list) or len(data) != len(outputs):
        raise ValueError("交易输出不完整")
    return tx, _uint(status.get("block_number"))


def _cell(tx: dict, index: int) -> tuple[str, int]:
    if index >= len(tx["outputs"]):
        raise ValueError("前序输出索引越界")
    cell = tx["outputs"][index]
    if (not isinstance(cell, dict) or "type" not in cell or cell["type"] is not None
            or tx["outputs_data"][index] != "0x"):
        raise ValueError("仅支持无类型且数据为空的 CKB 转账")
    lock = cell.get("lock")
    if not isinstance(lock, dict):
        raise ValueError("缺少输出锁")
    kind, args = lock.get("hash_type"), lock.get("args")
    valid_kind = kind in ("type", "data", "data1", "data2") or (type(kind) is int and 0 <= kind <= 3)
    if not valid_kind or not isinstance(args, str) or not re.fullmatch(r"0x(?:[0-9a-fA-F]{2}){0,100}", args):
        raise ValueError("无效的输出锁")
    _hash(lock.get("code_hash"))
    address, amount = chain.lock_to_address(lock), _uint(cell.get("capacity"))
    if not address or not amount:
        raise ValueError("无效的 CKB 输出")
    return address, amount


def verify(rpc: chain.ChainRPC, tx_hash: str, recipient: str, sender: str = "") -> dict:
    """Use the workbench's mainnet RPC. A missing sender cannot prove project-wallet ownership."""
    tx_hash = _hash(tx_hash)
    recipient = _address(recipient)
    if chain.decode_address(recipient)["code_hash"] in _MULTISIG_CODES:
        raise ValueError("主钱包或多签入金不能作为项目发放凭据")
    payer = _address(sender) if sender != "" else None
    tx, block = _transaction(rpc, tx_hash)
    inputs = tx.get("inputs")
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= MAX_INPUTS or len(tx["outputs"]) > MAX_OUTPUTS:
        raise ValueError("交易输入或输出数量不适合自动核验")

    # Resolve every spent outpoint, fetching a repeated parent transaction only once.
    parents, spent = {}, set()
    total_in = 0
    for item in inputs:
        prev = item.get("previous_output") if isinstance(item, dict) else None
        if not isinstance(prev, dict):
            raise ValueError("缺少前序输出")
        key, index = _hash(prev.get("tx_hash")), _uint(prev.get("index"))
        if key == tx_hash or (key, index) in spent:
            raise ValueError("重复或循环引用前序输出")
        spent.add((key, index))
        if key not in parents:
            parent, height = _transaction(rpc, key)
            if height > block:
                raise ValueError("前序交易区块高度异常")
            parents[key] = parent
        owner, amount = _cell(parents[key], index)
        if owner in (chain.MAIN_WALLET_ADDRESS, recipient) or (payer and owner != payer):
            raise ValueError("付款方不符、存在多个付款方或涉及主钱包及自转账")
        payer = owner
        total_in += amount

    # Only recipient cells count. The balance may include both change and miner fees.
    total_out = received = 0
    indices = []
    for index in range(len(tx["outputs"])):
        owner, amount = _cell(tx, index)
        total_out += amount
        if owner == recipient:
            received += amount
            indices.append(index)
        elif owner != payer:
            raise ValueError("存在非找零的其他收款方")
    if not indices or total_out > total_in or total_in >= 1 << 64:
        raise ValueError("无申请人收款输出或收支不符")
    whole, fraction = divmod(received, SHANNONS)
    return {"amount": f"{whole}.{fraction:08d}".rstrip("0").rstrip("."), "block": block, "outputs": indices}
