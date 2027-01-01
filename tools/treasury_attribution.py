"""T35: independently check proposed CKB round/wallet links in an offline capture.

A public announcement can corroborate the payer without identifying a payee.
Only an explicit, timely recipient disclosure and a specific output can add to
the verified payment subtotal. This module never classifies grant amounts.
"""
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import re

from spark_web import history_reconciliation as history, payment_guard, timeline_history
from tools import source_chain, source_facts, source_talk


_PAYMENT = re.compile(r"发放|拨付|拨款|转账|付款|支付|资助|disburs|payment|installment|paid|funding|tranche|transferred", re.I)
_WALLET = re.compile(r"多签|multi[ -]?sig", re.I)
_EXAMPLE = re.compile(r"示例|未发放|未支付|未拨付|举例|并非本项目|\b(?:example|unpaid|testnet|not (?:paid|disbursed))\b", re.I)


def _stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000


def _public(fetch, groups):
    """Use reviewed same-round topic links, never labels, grant sizes or names."""
    keys = groups | {t for t in (*timeline_history.AIRFI, *timeline_history.COMPLETED_BY_TOPIC)
                     if payment_guard.round_id(t) in groups}
    topics, posts, missing = {}, {}, set()
    for key in sorted(keys):
        try:
            topic = source_talk.collect(fetch, key)
        except ValueError:
            missing.add(payment_guard.round_id(key))
            continue
        if topic["issues"]:
            missing.add(payment_guard.round_id(key))
            continue
        topics[key] = topic
        for post in topic["post_stream"]["posts"]:
            posts[key, post["id"]] = post

    facts = source_facts.analyze(topics)
    for issue in facts["issues"]:
        if issue["code"] in {"invalid_topic_or_index", "topic_author_mismatch", "unclosed_markup"}:
            missing.add(payment_guard.round_id(issue["topic_id"]))
    hashes = defaultdict(set)
    for fact in facts["facts"]:
        if fact["kind"] == "tx" and fact["role"] == "committee" and fact["network"] != "eth":
            hashes[fact["topic_id"], fact["post_id"]].add((fact["value"], fact["network"]))
    by_group = defaultdict(list)
    for fact in facts["facts"]:
        if fact["kind"] != "post" or fact["role"] not in {"starter", "committee"}:
            continue
        key = fact["topic_id"]
        post = posts[key, int(fact["post_id"])]
        if type(post.get("version")) is not int or post["version"] < 1:
            continue
        body = source_facts._Body()
        body.feed(re.sub(r"^\s*>[^\n]*", "", post["cooked"], flags=re.M))
        body.close()
        if body.skip or body.code:
            continue
        # Retain the exact spelling. The historical renderer capitalizes some
        # prefixes. Normalize that prefix only, then require a valid checksum.
        literal = "".join(body.literal)
        addresses = {}
        for match in source_facts._ADDRESS.finditer(literal):
            if _EXAMPLE.search(literal[max(0, match.start()-75):match.end()]):
                continue
            raw = match[0]
            if raw.lower().startswith("ckb1"):
                try:
                    addresses[history._address("ckb1" + raw[4:] if raw.startswith("Ckb1") else raw)] = raw
                except ValueError:
                    continue
        ref = {k: fact[k] for k in ("topic_id", "floor", "post_id", "version", "digest",
                                    "user_id", "updated_at", "created_at", "role", "url")}
        group = payment_guard.round_id(key)
        if fact["role"] == "starter":
            for addr, raw in addresses.items():
                if not source_chain._is_multi(addr):
                    by_group[group].append(dict(ref, kind="recipient", value=addr, original=raw))
            continue
        if _WALLET.search(literal):
            for addr, raw in addresses.items():
                if source_chain._is_multi(addr) and addr != source_chain.TREASURY:
                    by_group[group].append(dict(ref, kind="multisig", value=addr, original=raw))
        if not _PAYMENT.search("".join(body.prose)):
            continue
        for tx, network in sorted(hashes[key, fact["post_id"]]):
            # Some old announcements give only a literal hash. Require CKB
            # context and later an exact match in the verified mainnet batch.
            pos = literal.lower().find(tx)
            if network == "unknown" and (pos < 0 or not re.search(r"\bCKB\b", literal, re.I)):
                continue
            context = literal[max(0, pos-95):pos] if pos >= 0 else "".join(body.prose)
            if not _EXAMPLE.search(context):
                by_group[group].append(dict(ref, kind="notice", value=tx, network=network))
    return by_group, missing, posts


def _timely(ref, instant, posts, fetch):
    """Do not backdate a new address in an old post to the post creation date."""
    if _stamp(ref["updated_at"]) <= instant:
        return ref
    if ref["version"] <= 1 or _stamp(ref["created_at"]) > instant:
        return None
    post = posts[ref["topic_id"], int(ref["post_id"])]
    changes, issues = source_talk._revision_chain(fetch, post)
    if issues:
        return None
    sha = hashlib.sha256(ref["value"].encode("ascii")).hexdigest()
    receipts = []
    for diff in changes:
        if _stamp(diff["edited_at"]) <= instant:
            break
        sides = diff["address_hashes"]
        if not sides or sides["before"] != [sha] or sides["after"] != [sha]:
            return None
        receipts.append({k: diff[k] for k in ("version", "url", "changes_sha256", "edited_at")})
    return dict(ref, revisions=receipts) if receipts else None


def _match(ledger, wallet, group, refs, missing, posts, fetch, owners):
    acct = ledger["wallets"].get(wallet)
    result = dict(round_id=group, evidence=refs, payments=[], paid={}, paid_complete=False,
                  fees_ckb=acct.get("fees_ckb") if acct else None)

    def finish(status, reason):
        return dict(result, status=status, reason=reason)

    if not fetch or missing or not acct or not acct.get("verified"):
        return finish("资料缺失", "缺少同轮公开原帖、完整索引或已核平的多签流水")
    notices = defaultdict(list)
    declarations = [r for r in refs if r["kind"] == "recipient"]
    announced = {r["value"] for r in refs if r["kind"] == "multisig"}
    if announced - {wallet}:
        return finish("存在冲突", "同轮委员公示的项目多签与映射不符")
    for ref in refs:
        if ref["kind"] != "notice":
            continue
        tx = ref["value"]
        row = ledger["transactions"].get(tx)
        if not row or row["source"] not in ledger["wallets"] or row["source"] == source_chain.TREASURY:
            continue
        if not any(c["kind"] == "external" for c in row["outputs"]):
            continue
        if row["source"] != wallet or owners[tx] != {group}:
            return finish("存在冲突", "同轮公示的付款来源不符，或多轮引用同笔付款")
        if row.get("block_timestamp_ms") and _stamp(ref["updated_at"]) >= row["block_timestamp_ms"]:
            notices[tx].append(ref)
    total = Counter()
    destinations = set()
    for tx in sorted(acct["hashes"]):
        row = ledger["transactions"][tx]
        if row["source"] != wallet:
            continue
        at = row.get("block_timestamp_ms")
        recipients = [v for r in declarations if (v := _timely(r, at, posts, fetch))] if at else []
        addresses = {v["value"] for v in recipients}
        active = recipients[0] if len(addresses) == 1 else None
        external = [c for c in row["outputs"] if c["kind"] == "external"]
        if (addresses and notices.get(tx) and external
                and not any(c["address"] in addresses for c in external)):
            return finish("存在冲突", "独立披露的收款地址与公示交易输出不符")
        for c in external:
            candidates = [r for r in recipients if r["value"] == c["address"]]
            if candidates:
                destinations.add(c["address"])
            matched = bool(active and candidates and notices.get(tx))
            result["payments"].append(dict(network="ckb", tx_hash=tx, output=c["index"],
                asset=c["asset"], amount=c["amount"], address=c["address"], block=row["block"],
                status="已核实" if matched else "待核实", notices=notices.get(tx, []),
                recipient=active if matched else None, recipient_ambiguous=len(addresses) > 1,
                candidate_refs=candidates))
            if matched:
                total[c["asset"]] += history._units(c)
    # A project may change address. Require the entire series to agree in
    # both directions, never resolve which address was active by recency.
    series = (len(destinations) > 1 and destinations == {r["value"] for r in declarations}
              and len({r["user_id"] for r in declarations}) == 1
              and all(p["candidate_refs"] for p in result["payments"]))
    if notices and (total or announced or series):
        result["paid"] = {a.lower(): history._decimal(n, history._PLACES[a]) for a, n in total.items()}
        result["paid_complete"] = all(p["status"] == "已核实" for p in result["payments"])
        if series and not total and not announced:
            return finish("已核实", "公示付款来源与全组付款前披露地址逐笔对应，多地址适用时间待核")
        return finish("已核实", "公示交易与多签来源吻合，实付按收款凭证逐输出核对")
    if notices or announced or declarations:
        return finish("部分核实", "缺少可交叉验证的公示交易、项目多签或付款前收款地址")
    return finish("待核实", "同轮缺少有效的独立公开依据")


def verify(ledger, labels, talk_fetch=None):
    """Expect a freshly verified source_chain.collect ledger and optional offline Talk reader."""
    if (ledger["network"] != "ckb" or ledger["issues"] or not ledger["summary"]["complete_within_scope"]):
        raise ValueError("未核平的批次不能验证归属")
    groups = {wallet: payment_guard.round_id(item["topic_id"]) for wallet, item in labels.items()}
    refs, missing, posts = _public(talk_fetch, set(groups.values())) if talk_fetch else ({}, set(), {})
    owners = defaultdict(set)
    for group, rows in refs.items():
        for ref in rows:
            if ref["kind"] == "notice":
                owners[ref["value"]].add(group)
    return {w: _match(ledger, w, g, refs.get(g, []), g in missing, posts, talk_fetch, owners)
            for w, g in groups.items()}
