"""Match one ledger claim against a previously captured, offline CKB RPC bundle.

The caller supplies the approved wallets, network and asset definitions from
independent records. A match demonstrates consistency of the supplied data
only. The caller must authenticate and pin the source separately before
posting a receipt. No RPC requests, signature checks or transfers occur here.
"""
from __future__ import annotations

import hashlib
import json
import re

from . import chain


_NETWORKS = {"mainnet": "ckb", "testnet": "ckt"}
_MULTISIG = {chain.decode_address(chain.MAIN_WALLET_ADDRESS)["code_hash"],
             chain.SHORT_CODE_HASHES[1][0]}
_LIMIT = 256


def _require(valid, reason):
    if not valid:
        raise ValueError(reason)


def bundle_digest(bundle):
    """Canonical attachment digest. It does not establish where a bundle came from."""
    try:
        body = json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("凭证附件无法规范化") from exc


def _hash(value):
    _require(isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{64}", value) and int(value, 16),
             "交易、区块或脚本哈希无效")
    return value.lower()


def _uint(value, digits=16):
    _require(isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{1,16}", value)
             and len(value) <= digits + 2, "链上整数格式或范围错误")
    return int(value, 16)


def _script(value):
    _require(isinstance(value, dict) and set(value) == {"code_hash", "hash_type", "args"}, "缺少完整脚本")
    kind, args = value["hash_type"], value["args"]
    if type(kind) is int:
        kind = {0: "data", 1: "type", 2: "data1"}.get(kind)
    _require(kind in ("type", "data", "data1", "data2") and isinstance(args, str)
             and re.fullmatch(r"0x(?:[0-9a-fA-F]{2}){0,256}", args), "脚本参数无效")
    return {"code_hash": _hash(value["code_hash"]), "hash_type": kind, "args": args.lower()}


def _address_lock(network, value):
    _require(isinstance(network, str) and network in _NETWORKS, "不支持的网络")
    _require(isinstance(value, str) and value.isascii() and value.lower().startswith(_NETWORKS[network] + "1"),
             "收付款地址网络不符")
    try:
        hrp, payload = chain.bech32_decode(value)
        script = _script(chain.decode_address(value))
        # The shared decoder recognises both historical bech32 and bech32m.
        # Enforce the checksum family of the actual address version here.
        encoded = (chain.bech32_encode(hrp, payload) if payload[0] == 0
                   else chain.bech32_encode(hrp, payload, const=1))
    except chain.ChainError as exc:
        raise ValueError("收付款地址无效") from exc
    _require(value.lower() == encoded and script["args"] != "0x", "收付款地址编码无效")
    if script["code_hash"] in _MULTISIG:
        _require(script["hash_type"] == "type" and len(script["args"]) in (42, 58), "多签地址格式无效")
    elif script["code_hash"] == chain.SHORT_CODE_HASHES[0][0]:
        _require(script["hash_type"] == "type" and len(script["args"]) == 42, "收款地址格式无效")
    return script


def canonical_address(network, value):
    """Canonicalise an address without inferring its owner or project."""
    script = _address_lock(network, value)
    return chain.encode_address(**script, hrp=_NETWORKS[network])


def _roles(network, kind, source, target):
    _require(source != target, "找零或自转账不能计入款项")
    treasury = _address_lock("mainnet", chain.MAIN_WALLET_ADDRESS)
    src_multi = source["code_hash"] in _MULTISIG
    dst_multi = target["code_hash"] in _MULTISIG
    if kind == "payout":
        _require(src_multi and source != treasury and not dst_multi, "实付须由项目多签付给已核对的申请人")
    elif kind == "funding":
        _require(network == "mainnet" and source == treasury and dst_multi, "入金须由主钱包转入项目多签")
    elif kind == "refund":
        _require(network == "mainnet" and src_multi and target == treasury, "退款须由项目多签退回主钱包")
    else:
        raise ValueError("资金方向无效")


def _asset(network, asset, registry):
    if asset == "CKB":
        return None, 8
    _require(isinstance(asset, str) and re.fullmatch("[A-Z][A-Z0-9_]{1,15}", asset)
             and asset != "USD" and isinstance(registry, dict), "资产尚未登记")
    spec = registry.get(asset)
    _require(isinstance(spec, dict) and spec.get("network") == network, "缺少对应网络的资产登记")
    decimals = spec.get("decimals")
    _require(type(decimals) is int and 0 <= decimals <= 38, "缺少有效的代币精度")
    return _script(spec.get("type")), decimals


def _units(amount, decimals):
    _require(isinstance(amount, str) and re.fullmatch(r"(0|[1-9][0-9]{0,38})(?:\.[0-9]{1,38})?", amount),
             "金额必须为非负十进制文本")
    whole, _, fraction = amount.partition(".")
    _require(len(fraction) <= decimals, "金额超过资产精度")
    units = int(whole + fraction.ljust(decimals, "0"))
    _require(units > 0, "凭证金额必须大于零")
    return units


def _transaction(result, expected_hash, network):
    _require(isinstance(result, dict) and result.get("network", network) == network and not result.get("error"),
             "交易来源缺失或网络不符")
    if "result" in result:
        _require(result.get("jsonrpc") == "2.0" and "transaction" not in result, "交易封装无效")
        result = result["result"]
    _require(isinstance(result, dict) and result.get("network", network) == network, "交易内容缺失")
    status, tx = result.get("tx_status"), result.get("transaction")
    _require(isinstance(status, dict) and status.get("status") == "committed", "交易尚未确认")
    _require(isinstance(tx, dict) and _hash(tx.get("hash")) == expected_hash, "交易哈希不匹配")
    outputs, data = tx.get("outputs"), tx.get("outputs_data")
    _require(isinstance(outputs, list) and 0 < len(outputs) <= _LIMIT
             and isinstance(data, list) and len(data) == len(outputs), "缺少完整的交易输出或超出离线核对范围")
    return tx, _uint(status.get("block_number")), _hash(status.get("block_hash"))


def _cell(tx, index, token):
    _require(type(index) is int and 0 <= index < len(tx["outputs"]), "交易输出索引无效")
    cell, data = tx["outputs"][index], tx["outputs_data"][index]
    _require(isinstance(cell, dict) and "type" in cell, "缺少输出类型")
    owner, capacity = _script(cell.get("lock")), _uint(cell.get("capacity"))
    _require(capacity, "输出容量为零")
    if cell["type"] is None:
        _require(data == "0x", "普通转账输出带有未知数据")
        return owner, capacity, 0
    _require(token is not None and _script(cell["type"]) == token, "未核对的代币类型，不能按容量计入实付")
    _require(isinstance(data, str) and re.fullmatch(r"0x[0-9a-fA-F]{32}", data), "不支持的代币数量编码")
    return owner, capacity, int.from_bytes(bytes.fromhex(data[2:]), "little")


def _inputs(bundle, tx, source, token, network, block, block_hash):
    parents, inputs = bundle.get("parents"), tx.get("inputs")
    _require(isinstance(inputs, list) and 0 < len(inputs) <= _LIMIT and isinstance(parents, dict)
             and 0 < len(parents) <= _LIMIT, "缺少完整的输入和前序交易或超出离线核对范围")
    by_hash = {_hash(key): row for key, row in parents.items()}
    _require(len(by_hash) == len(parents), "前序交易有重复哈希")
    spent = set()
    capacity = quantity = 0
    for item in inputs:
        ref = item.get("previous_output") if isinstance(item, dict) else None
        _require(isinstance(ref, dict), "未找到前序输出")
        key, index = _hash(ref.get("tx_hash")), _uint(ref.get("index"), 8)
        _require(key != _hash(tx["hash"]) and (key, index) not in spent, "重复或循环引用前序输出")
        spent.add((key, index))
        parent, height, parent_hash = _transaction(by_hash.get(key), key, network)
        _require(height <= block and (height == block) == (parent_hash == block_hash), "前序区块不一致")
        owner, shannons, tokens = _cell(parent, index, token)
        _require(owner == source, "前序输出与付款钱包不符或存在多个付款方")
        capacity += shannons
        quantity += tokens
    return capacity, quantity, sorted(f"{key}:{index}" for key, index in spent)


def verify(bundle, *, network, tx_hash, output_index, asset, amount, sender,
           recipient, kind, token_registry=None):
    """Match only output_index. Other outputs, even to the same recipient, are separate claims.

    bundle contains network, transaction (get_transaction result), and parents
    keyed by transaction hash. Token definitions come from trusted configuration
    keyed by symbol with network, type (complete script), and decimals.
    fee_shannons is for the whole transaction. Count it once per network/hash.
    Missing or conflicting evidence raises ValueError for manual reconciliation.
    """
    _require(isinstance(bundle, dict) and bundle.get("network") == network, "凭证网络不符")
    source, target = _address_lock(network, sender), _address_lock(network, recipient)
    _roles(network, kind, source, target)
    token, decimals = _asset(network, asset, token_registry)
    units = _units(amount, decimals)
    tx_hash = _hash(tx_hash)
    tx, block, block_hash = _transaction(bundle.get("transaction"), tx_hash, network)
    owner, capacity, tokens = _cell(tx, output_index, token)
    _require(owner == target, "指定输出与收款钱包不符")
    _require(units == (tokens if token else capacity), "指定输出金额或资产不符")
    incoming, acquired, inputs = _inputs(bundle, tx, source, token, network, block, block_hash)
    cells = [_cell(tx, i, token) for i in range(len(tx["outputs"]))]
    outgoing = sum(cell[1] for cell in cells)
    _require(outgoing <= incoming < 1 << 64 and acquired == sum(cell[2] for cell in cells),
             "交易容量或代币收支不符")
    normalized = amount.rstrip("0").rstrip(".") if "." in amount else amount
    return dict(status="matched_offline", network=network, tx_hash=tx_hash, output_index=output_index,
                asset=asset, asset_id=bundle_digest(token) if token else "CKB", amount=normalized,
                units=units, decimals=decimals, kind=kind, fee_shannons=incoming - outgoing,
                block_number=block, block_hash=block_hash, bundle_digest=bundle_digest(bundle),
                input_refs=inputs, change_shannons=sum(c for owner,c,_ in cells if owner == source),
                change_indices=[i for i,cell in enumerate(cells) if cell[0] == source],
                output_count=len(cells),
                sender=chain.encode_address(**source, hrp=_NETWORKS[network]),
                recipient=chain.encode_address(**target, hrp=_NETWORKS[network]))
