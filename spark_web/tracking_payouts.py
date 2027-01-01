"""Final report evidence for the read-only timeline, independent of the payment ledger."""

import re
from decimal import Decimal

from . import chain, execution_signals as signals, project_tracking as tracking, timeline_history, tracking_chain
from .timeline_funding_history import HISTORY
from .timeline_payout_history import REPORTS

ASSETS = ("CKB", "USDI", "USDT")


def round_id(topic, status):
    # Use only reviewed, same-round associations. Never join by title or author.
    if status == "Completion":
        return timeline_history.COMPLETED_BY_TOPIC.get(topic, topic)
    if status == "Closure" and topic in timeline_history.AIRFI:
        return timeline_history.AIRFI[0]
    return topic


def _archive(topic, status):
    report = REPORTS.get(round_id(topic, status))
    return report if report and report["status"] == status else None


def _visible(post):
    return not any(post.get(key) for key in ("deleted_at", "hidden", "user_deleted"))


def _stamp(post):
    if not post or not _visible(post):
        return ""
    return signals.request_digest(str(post.get("username") or "").lower() + " " + signals.applicant_text(post))


def _recipient(posts, floor):
    # Only an independently published recipient. Never treat the author of
    # a standalone committee report or its treasury address as the applicant.
    author = str(posts.get(1, {}).get("username") or "").lower()
    if not author or author in tracking.COMMITTEE_USERS:
        return ""
    addresses = set()
    for number, post in posts.items():
        if number >= floor or not _visible(post) or str(post.get("username") or "").lower() != author:
            continue
        for a in chain.ADDRESS_RE.findall(signals.applicant_text(post).lower()):
            if not a.startswith("ckb1"):
                continue
            try:
                addresses.add(chain.encode_address(**chain.decode_address(a)))
            except (chain.ChainError, ValueError):
                continue
    return next(iter(addresses)) if len(addresses) == 1 else ""


def _sources(report):
    yield report
    for payment in report["payments"]:
        yield payment
        for key in ("recipient", "payer"):
            if key in payment:
                yield payment[key]


def _supporting(posts, topic, notices):
    """Keep earlier verified notices when closing a project, but don't infer a final total."""
    result = {}
    author = str(posts.get(1, {}).get("username") or "").lower()
    if not author or author in tracking.COMMITTEE_USERS:
        return result
    for key, notice in notices.items():
        proof = notice.get("chain")
        floor = int(key)
        if not proof or notice.get("recheck") or _stamp(posts.get(floor)) != notice.get("digest"):
            continue
        recipient = posts.get(notice["recipient_floor"])
        if (not recipient or not _visible(recipient)
                or str(recipient.get("username") or "").lower() != author):
            continue
        if not any(signals.request_digest(a) == notice["recipient_key"]
                   for a in chain.ADDRESS_RE.findall(signals.applicant_text(recipient))):
            continue
        # At close-out the old In-Progress snapshot may predate an edit.
        # Apply the same recipient check as an ongoing refresh, using only
        # addresses published before the original notice, not the report.
        if key not in HISTORY.get(topic, {}) and not _recipient(posts, floor):
            continue
        tx = notice["payment"]["tx_hash"]
        result[tx] = dict(tx_hash=tx, topic_id=topic, floor=floor, chain="ckb", unit="CKB",
                          value=proof["amount"], block=proof["block"], outputs=proof["outputs"], match=True)
    return result


def capture(posts, topic, status, title="", prior=None, *, notices=None, rpc=None):
    """Called on complete forum fetches only. No raw posts or addresses are retained."""
    from . import receipt_retry
    from .payout_reports import scan

    by_floor = {int(p.get("post_number") or 0): p for p in posts}
    archive = _archive(topic, status)
    report = scan(posts, status, title)
    if archive:
        # A complete re-fetch supersedes the archive's assumptions. A removed
        # source in one topic invalidates its whole round, including sibling posts.
        floors = {r["floor"] for r in _sources(archive) if r["topic_id"] == topic}
        stamps = {str(n): _stamp(by_floor.get(n)) for n in sorted(floors)}
        newer = bool(report and topic == archive["topic_id"] and report["floor"] > archive["floor"])
        return dict(status=status, stamps=stamps, newer=newer)
    support = _supporting(by_floor, topic, HISTORY.get(topic, {}) if notices is None else notices)
    if not report:
        return dict(topic_id=topic, status=status, incomplete=True, payments=list(support.values()))

    recipient = _recipient(by_floor, report["floor"])
    fingerprint = signals.request_digest(recipient) if recipient else ""
    previous = prior or {}
    resume = (fingerprint and previous.get("recipient_key") == fingerprint
              and previous.get("topic_id") == topic and previous.get("status") == status
              and previous.get("floor") == report["floor"])
    reuse = resume and previous.get("digest") == report["digest"]
    cached = {p["tx_hash"]: p for p in previous.get("payments", [])
              if p.get("value") and p["floor"] == report["floor"]} if reuse else {}
    ethereum = set(report.get("ethereum_hashes", ()))
    payments = []
    pending = {}
    for tx in dict.fromkeys(report["hashes"]):
        if tx in ethereum:
            # USDT was exceptional. Only independently reviewed historical
            # transfer logs are used, never an amount inferred from a link.
            payments.append(dict(tx_hash=tx, topic_id=topic, floor=report["floor"], chain="ethereum"))
            continue
        earlier = support.pop(tx, None)
        if earlier or tx in cached:
            payments.append(earlier or cached[tx])
            continue
        item = dict(tx_hash=tx, topic_id=topic, floor=report["floor"], chain="ckb")
        payments.append(item)
        if recipient:
            pending[tx] = item
    for item in receipt_retry.batch(topic, status, pending, resume=resume):
        try:
            rpc = rpc or chain.ChainRPC(url=chain.DEFAULT_RPC_URL, retries=1, timeout=4)
            proof = tracking_chain.verify(rpc, item["tx_hash"], recipient)
        except (chain.ChainError, OSError, ValueError, KeyError, TypeError):
            continue
        item.update(unit="CKB", value=proof["amount"], block=proof["block"],
                    outputs=proof["outputs"], match=True)
    return dict(topic_id=topic, status=status, floor=report["floor"], kind=report["kind"],
                recipient_key=fingerprint, digest=report["digest"], payments=payments + list(support.values()),
                incomplete=report["incomplete"] or bool(support) or not payments)


def peers_for(row, projects):
    topic, status = str(row["topic_id"]), row["current_status"]
    group = round_id(topic, status)
    return [row] + [r for r in projects if r.get("current_status") == status
                    and str(r.get("topic_id")) != topic and round_id(str(r.get("topic_id")), status) == group]


def _evidence(row, peers):
    topic, status = str(row["topic_id"]), row["current_status"]
    archive = _archive(topic, status)
    if not archive:
        data = row.get("payout_report") or {}
        return (data if data.get("status") == status and data.get("topic_id") == topic else {}), False
    for peer in peers:
        snapshot = peer.get("payout_report")
        if snapshot is None:
            continue  # Public baseline before this version's first complete refresh.
        if snapshot.get("status") != status or snapshot.get("newer"):
            return archive, True
        for source in _sources(archive):
            if source["topic_id"] == str(peer["topic_id"]):
                if snapshot.get("stamps", {}).get(str(source["floor"])) != source["digest"]:
                    return archive, True
    return archive, False


def _totals(report, receipts):
    """A partially verified report must never masquerade as the cumulative amount."""
    amounts, seen = {}, {}
    incomplete = report.get("incomplete", False)
    for item in report.get("payments", ()):
        tx = item["tx_hash"]
        if not re.fullmatch(r"0x[0-9a-f]{64}", tx):
            incomplete = True
            continue
        receipt = dict(tx_hash=tx, floor=item["floor"], topic_id=item["topic_id"], chain=item["chain"])
        if not item.get("value"):
            receipts.append(dict(receipt, status="待核", display="", source="报告列示交易"))
            incomplete = True
            continue
        unit, amount = item["unit"], Decimal(item["value"])
        positions = tuple(item["outputs"]) if "outputs" in item else (item["index"],)
        keys = {(item["chain"], tx, n) for n in positions}
        signature = (positions, unit, amount, item["match"])
        if keys & seen.keys():
            if any(seen.get(key) != signature for key in keys):
                incomplete = True
            continue
        seen.update(dict.fromkeys(keys, signature))
        amounts[unit] = amounts.get(unit, Decimal(0)) + amount
        label = "日志" if item["chain"] == "ethereum" else "输出"
        source = f"区块 {item['block']} · {label} " + "、".join(map(str, positions))
        if item.get("indirect"):
            source += " · 原帖链接有误，已沿前序输出核对"
        receipts.append(dict(receipt, status="已核" if item["match"] else "仅核付款端",
                             display=f"{amount:,f} {unit}", source=source))
    if incomplete:
        return []
    return [dict(value=format(amounts[u], "f"), unit=u) for u in ASSETS if u in amounts]


def project(row, peers, field):
    """Return a display projection only. No write to the historical or live ledger."""
    group = round_id(str(row["topic_id"]), row["current_status"])
    report, changed = _evidence(row, peers)
    refs, notes, receipts = [], [], []
    paid = field()
    applicable = changed or report.get("kind") != "未立项"
    if report.get("floor"):
        refs.append(dict(topic_id=report["topic_id"], floor=report["floor"], label=report["kind"]))
    if changed:
        paid["conflict"] = True
        notes.append("报告或付款依据已更改或撤回，请重新核对。")
    elif not applicable:
        paid.update(display="不适用", source="未见立项")
    elif report:
        assets = _totals(report, receipts)
        if assets:
            paid = field(**assets[0]) if len(assets) == 1 else field()
            paid.update(assets=assets, source=report["kind"] + " · 链上转账",
                        display=" + ".join(format(Decimal(a["value"]), ",f") + " " + a["unit"] for a in assets))
            if any(r["status"] == "仅核付款端" for r in receipts):
                paid["conflict"] = True
                notes.append("报告与项目多签转出吻合，缺少独立的收款地址依据。")
        else:
            paid["conflict"] = True
            notes.append("付款依据不完整，暂不合计。")
    else:
        notes.append("未取得可核对的结项报告或终止公告。")
    if any(p.get("evidence_complete") is False for p in peers) and report:
        notes.append("最近一次论坛抓取不完整，保留上次核对结果。")
    # Historical tokens remain visible but are never new denomination choices.
    restricted = not applicable or any(p.get("unit") in ("USDI", "USDT") for p in report.get("payments", ()))
    return dict(approved=field(), paid=paid, notes=notes, references=refs, receipts=receipts,
                round_id=group, applicable=applicable, reset_only=restricted)
