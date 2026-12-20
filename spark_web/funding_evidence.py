"""One offline view of forum grants and verified recipient outputs for a single topic."""
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
import re

from . import project_tracking as tracking
from .timeline_funding_history import HISTORY


@lru_cache(maxsize=1)
def _index(path, inode, size, modified, changed):
    # Tracking is atomically replaced on save. Cache only compact immutable-by-
    # convention inputs, never a computed balance or a database transaction.
    return {str(row["topic_id"]): {k: row[k] for k in (
        "topic_id", "current_status", "funding_notices", "funding_overrides", "payout_report") if k in row}
        for row in tracking.load(for_update=True)["projects"]}


def rows():
    path = tracking.PROJECT_TRACKING_PATH
    try:
        info = path.stat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError("时间线资金依据无法读取，请先核对文件") from exc
    return _index(path, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _valid_output(item):
    proof = item.get("chain")
    if not isinstance(proof, dict):
        return False
    indexes = proof.get("outputs")
    amount = proof.get("amount")
    return (isinstance(amount, str) and re.fullmatch(r"[0-9]{1,21}(?:\.[0-9]{1,8})?", amount)
            and Decimal(amount) > 0 and type(proof.get("block")) is int and proof["block"] > 0
            and isinstance(indexes, list) and indexes and all(type(i) is int and i >= 0 for i in indexes)
            and len(set(indexes)) == len(indexes)
            and type(item.get("recipient_floor")) is int and item["recipient_floor"] > 0
            and re.fullmatch("[0-9a-f]{64}", str(item.get("recipient_key", ""))))


@dataclass
class Evidence:
    indexed: bool = False
    overrides: dict = field(default_factory=dict)
    notices: dict = field(default_factory=dict)
    by_hash: dict = field(default_factory=dict)
    ambiguous: set = field(default_factory=set)
    verified: dict = field(default_factory=dict)
    grants: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)


def _positive(value, *, usd=False):
    places, width = (2, 9) if usd else (8, 21)
    return (isinstance(value, str) and re.fullmatch(rf"[0-9]{{1,{width}}}(?:\.[0-9]{{1,{places}}})?", value)
            and Decimal(value) > 0)


def collect(topic, row=None):
    """Never restore an archived notice after a complete refresh has superseded it."""
    topic = str(topic)
    if row is None:
        row = rows().get(topic, {})
    original = HISTORY.get(topic, {})
    result = Evidence(indexed=bool(original) or "funding_notices" in row,
                      overrides=row.get("funding_overrides") or {})
    source = row.get("funding_notices", original)
    if not isinstance(source, dict) or str(row.get("topic_id", topic)) != topic:
        raise ValueError("时间线资金凭据与项目不符")
    if original.keys() - source.keys():
        result.errors.append("已归档的公告未出现在最新记录中，请核对原帖")
    parts = {}
    for key, raw in source.items():
        if not re.fullmatch(r"[1-9][0-9]{0,8}", str(key)) or not isinstance(raw, dict):
            raise ValueError("时间线资金凭据格式错误")
        floor = int(key)
        item = dict(raw)
        result.notices[str(key)] = item
        if item.get("recheck"):
            result.errors.append(f"第 {floor} 楼资金依据已变化，请核对原帖")
        elif item.get("grant"):
            grant = item["grant"]
            if (not isinstance(grant, (list, tuple)) or len(grant) != 2
                    or not _positive(grant[0], usd=True) or not _positive(grant[1])):
                result.errors.append(f"第 {floor} 楼立项总额格式有误，请核对")
            else:
                result.grants[floor] = grant
        payment = item.get("payment")
        if not payment:
            if item.get("warning") and not item.get("grant"):
                result.errors.append(f"第 {floor} 楼资金依据不完整，请核对原帖")
            continue
        if not isinstance(payment, dict) or (
                "amount" in payment and not _positive(payment["amount"])) or (
                "percent" in payment and (not _positive(payment["percent"]) or Decimal(payment["percent"]) > 100)):
            raise ValueError("时间线付款金额或比例无效")
        tx = str(payment.get("tx_hash", "")).lower()
        part = payment.get("part")
        if not re.fullmatch("0x[0-9a-f]{64}", tx) or not isinstance(part, str) or not part:
            raise ValueError("时间线付款期次或交易哈希无效")
        parts.setdefault(part, set()).add(tx)
        if not _valid_output(item):
            item.pop("chain", None)
        if item.get("recheck"):
            result.ambiguous.add(tx)
        old = result.by_hash.get(tx)
        if old:
            prior = old[1]
            if (prior["payment"]["part"] != part or any(
                    k in prior["payment"] and k in payment and Decimal(prior["payment"][k]) != Decimal(payment[k])
                    for k in ("amount", "percent")) or (prior.get("chain") and item.get("chain") and
                    (prior["chain"] != item["chain"] or prior["recipient_key"] != item["recipient_key"]))):
                result.ambiguous.add(tx)
        if not old or not old[1].get("chain") or floor < old[0] and item.get("chain"):
            result.by_hash[tx] = (floor, item)
    for group in parts.values():
        if len(group) > 1:
            result.ambiguous.update(group)
    if result.ambiguous:
        result.errors.append("同一期次或同一交易的凭据有冲突，请核对实际付款")
    for tx, (floor, item) in result.by_hash.items():
        if tx in result.ambiguous:
            continue
        if not item.get("chain"):
            result.errors.append(f"第 {floor} 楼未核实收款输出，请核对实际付款")
            continue
        p = item["payment"]
        amount = item["chain"]["amount"]
        if p.get("amount") and Decimal(p["amount"]) != Decimal(amount):
            result.errors.append(f"第 {floor} 楼公告金额与收款输出不符，请核对")
            continue
        result.verified[tx] = dict(floor=floor, amount=amount, part=p["part"], percent=p.get("percent", ""))
    return result


def verified(topic, row=None):
    return collect(topic, row).verified


def corroborated(body, floor, receipts):
    """A historical edit is usable only with an independently verified public receipt."""
    from . import funding_notices, settlement

    facts = funding_notices.extract(body).get("payment")
    if not facts:
        return None
    tx = facts["tx_hash"].lower()
    match = receipts.get(tx)
    if not match or match["floor"] != floor or match["part"] != facts["part"]:
        return None
    if Decimal(match["amount"]) != Decimal(facts["amount"]):
        return None
    clause = funding_notices._disbursement(funding_notices._plain(body))[1]
    percentages = re.findall(r"(?<![\d.])([0-9]{1,3}(?:\.[0-9]+)?)\s*[%％]", clause)
    if (match.get("percent") and percentages
            and {Decimal(p) for p in percentages} != {Decimal(match["percent"])}):
        return None
    try:
        if settlement._note_hashes(body) != {tx}:
            return None
    except ValueError:
        return None
    return match
