"""Offline-first funds register. No RPC, signing, external writes or automatic approvals.

An explicit import creates the tables in the local copy only. Source observations
are never postings. Entries describe matched historical outputs, not instructions
to move money. Old accounting and API v1 projections remain independent.
"""
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
import json
import re
import sqlite3

from . import business_records, chain, decision_store, execution_funds, forum_intake, ledger_proof, payment_guard
from .storage import Store, checksum

_TABLES = {"fund_sources_v1", "fund_events_v1"}
_SHANNONS = 100_000_000
_DDL = (
    """CREATE TABLE fund_sources_v1(
        ref TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL, topic TEXT NOT NULL,
        body TEXT NOT NULL, digest TEXT NOT NULL)""",
    """CREATE TABLE fund_events_v1(
        seq INTEGER PRIMARY KEY, previous TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
        action TEXT NOT NULL, actor TEXT NOT NULL, body TEXT NOT NULL,
        audit_id INTEGER UNIQUE NOT NULL REFERENCES audit_events(id))""",
)
encode = decision_store.encode


class LedgerError(ValueError):
    pass


def require(ok, message="台账记录与原始依据不一致，请保留副本并复核"):
    if not ok:
        raise LedgerError(message)


def _tables(conn):
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('fund_sources_v1','fund_events_v1')")}
    require(not names or names == _TABLES, "资金台账结构不完整")
    return bool(names)


def _digest(rows):
    return checksum(sorted((r["ref"], r["kind"], r["topic"], checksum(r["body"])) for r in rows))


def facts(conn):
    result = []
    for ref, kind, topic, raw, digest in conn.execute(
            "SELECT ref,kind,topic,body,digest FROM fund_sources_v1 ORDER BY ref"):
        body = json.loads(raw)
        require(isinstance(body, dict) and checksum(body) == digest)
        result.append(dict(ref=ref, kind=kind, topic=topic, body=body))
    return result


def _events(conn):
    history = []
    previous = ""
    for seq, prev, digest, action, actor, raw, audit, a_actor, a_op, a_target, details in conn.execute("""
        SELECT e.seq,e.previous,e.digest,e.action,e.actor,e.body,e.audit_id,
               a.actor,a.action,a.target,a.details_json FROM fund_events_v1 e
        LEFT JOIN audit_events a ON a.id=e.audit_id ORDER BY e.seq"""):
        body = json.loads(raw)
        require(seq == len(history)+1 and previous == prev and
                checksum([seq, prev, action, actor, body]) == digest)
        require(actor == a_actor and a_op == "fund_ledger_" + action and a_target == digest
                and json.loads(details) == {"sequence": seq, "previous": prev})
        require(action in ({"import"} if not history else {"receipt", "void", "review"}))
        history.append(dict(id=digest, action=action, body=body, actor=actor, audit_id=audit))
        previous = digest
    return history


def validate(conn):
    """Validate on restore/startup and before posting. Old databases remain untouched."""
    if not _tables(conn):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_events'").fetchone():
            require(not conn.execute("SELECT 1 FROM audit_events WHERE action GLOB 'fund_ledger_*' LIMIT 1").fetchone())
        return []
    history = _events(conn)
    records = facts(conn)
    require(history and history[0]["body"]["manifest"] == _digest(records))
    if any(e["action"] == "review" for e in history):
        from . import fund_review
        fund_review._replay(history, records)
    require(len(history) == conn.execute(
        "SELECT count(*) FROM audit_events WHERE action GLOB 'fund_ledger_*'").fetchone()[0])
    return history


def validate_file(database):
    if not database.is_file():
        return
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        validate(conn)


def _append(conn, history, action, actor, body):
    require(isinstance(actor, str) and 0 < len(actor.strip()) <= 128, "缺少复核人")
    seq = len(history)+1
    previous = history[-1]["id"] if history else ""
    digest = checksum([seq, previous, action, actor, body])
    Store.audit_in(conn, actor, "fund_ledger_" + action, digest, dict(sequence=seq, previous=previous))
    conn.execute("INSERT INTO fund_events_v1 VALUES(?,?,?,?,?,?,last_insert_rowid())",
                 (seq, previous, digest, action, actor, encode(body)))
    return digest


def stage(conn, rows, actor):
    """Import exactly one immutable source set. A changed set needs a new rehearsal copy."""
    require(conn.in_transaction and rows, "请在专用事务中导入完整资料")
    require(len({r["ref"] for r in rows}) == len(rows), "来源编号重复")
    manifest = _digest(rows)
    prior = validate(conn)
    if prior:
        first = prior[0]
        require(first["body"]["manifest"] == manifest, "资料版本变化，必须保留原批次并使用新副本")
        return first["id"]
    for ddl in _DDL:
        conn.execute(ddl)
    conn.executemany("INSERT INTO fund_sources_v1 VALUES(?,?,?,?,?)",
                     ((r["ref"], r["kind"], r["topic"], encode(r["body"]), checksum(r["body"])) for r in rows))
    return _append(conn, [], "import", actor, dict(manifest=manifest, counts=dict(Counter(r["kind"] for r in rows))))


def _active(history):
    voided = {e["body"]["target"] for e in history if e["action"] == "void"}
    return {e["id"]: e["body"] for e in history if e["action"] == "receipt" and e["id"] not in voided}


def _current(conn):
    meetings = decision_store.read(conn)
    require(meetings is not None, "请先建立正式决议版本")
    return {m["id"]: m for m in meetings if m.get("id") and not m.get("automatic")}


def _matches(source, current):
    meeting = current.get(source["meeting_id"])
    return meeting is not None and checksum(meeting) == source["meeting_digest"]


def _reason(text):
    require(isinstance(text, str) and 0 < len(text.strip()) <= 500, "需要可追溯的复核理由")
    return text.strip()


def is_rounding(expected, actual):
    """Compare a fractional CKB reference and a whole CKB payment in shannons.

    Either adjacent whole amount is plausible. This is not an allowance on
    integer approvals, a transfer instruction, or an override of the grant cap.
    """
    return (type(expected) is int and type(actual) is int and expected > 0 and actual > 0
            and expected % _SHANNONS != 0 and actual % _SHANNONS == 0
            and abs(actual - expected) < _SHANNONS)


def _check_payout(row, current, amount, usage):
    # Round at most once for the whole instalment, not independently for every
    # output. After the instalment closes, corrections require an explicit void.
    approved = row["payout_units"]
    prior = usage["decision_payout"]
    total = prior + amount
    require(approved and not is_rounding(approved, prior)
            and (total <= approved or is_rounding(approved, total)), "本次超出批准的实付额度")
    grant = row["grant_units"]
    require(grant and amount + usage["payout"] <= grant, "超出本轮资助总额")
    if total > approved:
        # A decision may mention earlier paid/reserved sums not captured as
        # receipts yet. Do not use that space to accommodate upward rounding.
        original = next((r for r in current[row["meeting_id"]]["resolutions"]
                         if checksum(r) == row["row_digest"]), None)
        require(original, "缺少原始批准依据")
        paid, reserved = execution_funds._balances(original)
        require(paid + reserved + total <= grant, "超出本轮资助总额")


def _beneficiary(conn, topic, url, proof, original=None):
    if proof["kind"] != "payout":
        return ""
    posts = forum_intake.read(conn, topic).get("posts", {})
    first = posts.get("1", {})
    post = posts.get(url.rsplit("/", 1)[1], {})
    require(not first.get("restricted") and not post.get("restricted") and first.get("username")
            and first["username"] == post.get("username"), "收款地址缺少申请人原楼")
    floor = int(url.rsplit("/", 1)[1])
    for number, later in posts.items():
        if int(number) <= floor:
            continue
        require(not later.get("restricted"), "后续楼层不可见，请核对收款地址变更")
        if later.get("username") != first["username"]:
            continue
        text = later.get("text", "")
        changed = re.search(r"(?:更换|修改|变更|更改|更新|改用).{0,18}(?:钱包|地址)|"
                            r"(?:change|replace|new|updated?).{0,40}(?:wallet|address)", text, re.I)
        require(not later.get("address_mentioned") and not changed
                and not ("[已隐藏]" in text and re.search(r"address|wallet|地址|钱包|^\[已隐藏\]$", text, re.I)),
                "申请人后续提及地址，请核对生效楼层")
    if original is not None:
        # Stored forum text is already redacted. Match the supplied original
        # to its captured digest before reading addresses. Never store it.
        from .forum import clean_html
        require(isinstance(original, str) and checksum(original) == post.get("digest"), "申请人原楼版本不一致")
        require(not re.search(r"<(?:blockquote|aside)\b|\[quote|^>", original, re.I | re.M), "含引用的地址需复核")
        addresses = {ledger_proof.canonical_address("mainnet", address)
                     for address in chain.ADDRESS_RE.findall(clean_html(original).lower())}
        require(addresses == {proof["recipient"]}, "申请人原楼地址缺失、存在歧义或与输出不符")
    return checksum([first, post])


def post(store, *, actor, revision, claim, decision_ref, wallet_ref, recipient_source,
         bundle, pinned_digest, reason, token_registry=None, applicant_original=None):
    """Trusted local recorder only. No HTTP/MCP write interface. No chain broadcasting.

    The caller must have independently checked the RPC snapshot and beneficiary
    reference. A matched offline bundle is never a live settlement attestation.
    """
    require(pinned_digest == ledger_proof.bundle_digest(bundle), "离线凭证来源摘要不符")
    require(set(claim) == {"network", "tx_hash", "output_index", "asset", "amount", "sender", "recipient", "kind"})
    proof = ledger_proof.verify(bundle, **claim, token_registry=token_registry)
    require(proof["network"] == "mainnet", "主账不接收测试网记录")
    require(isinstance(recipient_source, str) and re.fullmatch(
        r"https://talk\.nervos\.org/t/(?:[\w-]+/)?[1-9]\d*/[1-9]\d*", recipient_source), "缺少独立的收款依据原楼")
    with store.transaction() as conn:
        history = validate(conn)
        require(history and history[-1]["id"] == revision, "请重载最新台账")
        by_id = {r["ref"]: r for r in facts(conn)}
        source, wallet = by_id.get(decision_ref), by_id.get(wallet_ref)
        require(source and source["kind"] == "decision" and wallet and wallet["kind"] == "wallet",
                "缺少决议或项目钱包记录")
        row, page = source["body"], wallet["body"]
        topic = source["topic"]
        group = payment_guard.round_id(topic)
        require(topic and topic == wallet["topic"] and not page["issues"]
                and business_records.meeting_topic({"main_post_url": recipient_source}) == topic,
                "项目、收款原楼或多签映射待核")
        current = _current(conn)
        require(_matches(row, current) and row["eligible"] and not row["issues"], "决议过期或缺少批准依据")
        require(proof["asset"] == "CKB", "历史代币可核验，缺少同资产正式批准字段时禁止入实付")
        require(page["wallet"] == (proof["recipient"] if proof["kind"] == "funding" else proof["sender"]),
                "非指定项目钱包")
        require(proof["kind"] != "payout" or proof["recipient"] !=
                ledger_proof.canonical_address("mainnet", chain.MAIN_WALLET_ADDRESS), "主钱包收回不能作为项目实付")
        require(proof["kind"] != "payout" or applicant_original, "需要申请人原楼和收款地址")
        beneficiary = _beneficiary(conn, topic, recipient_source, proof, applicant_original)
        tx, pos = proof["tx_hash"], proof["output_index"]
        for fact in by_id.values():
            body = fact["body"]
            if fact["kind"] == "decision" and fact["ref"] != decision_ref and fact["topic"] == topic:
                require(not body.get("eligible") or (body["week"], body["round"]) != (row["week"], row["round"]),
                        "同轮存在多份批准记录")
            if body.get("tx") != tx:
                continue
            if fact["kind"] in {"archive_output", "notice_output"} and body.get("index") in (None, pos):
                require(body.get("index") == pos and payment_guard.round_id(fact["topic"]) == group and body.get("matched")
                        and body.get("asset") == proof["asset"] and Decimal(body["amount"]) == Decimal(proof["amount"])
                        and proof["kind"] == "payout", "历史凭证存在未决归属或金额冲突")
            if fact["kind"] == "decision" and body.get("settlement_tx"):
                require(fact["ref"] == decision_ref, "其他决议已引用同一笔交易")
        active = _active(history)
        amount, usage = proof["units"], Counter()
        project_fees = {}
        for entry in active.values():
            payment = entry["proof"]
            if payment["tx_hash"] == tx:
                require(payment["output_index"] != pos, "交易输出已登记")
                require(payment["bundle_digest"] == pinned_digest, "同一交易的凭证来源不一致")
            else:
                require(set(payment["input_refs"]).isdisjoint(proof["input_refs"]),
                        "不同交易引用同一前序输出，请核对离线来源")
            if entry["group"] == group:
                require(entry["wallet"] == page["wallet"], "同一资助轮钱包冲突")
                usage[payment["kind"]] += payment["units"]
                if payment["kind"] in {"payout", "refund"}:
                    project_fees[payment["tx_hash"]] = payment["fee_shannons"]
                if entry["decision_ref"] == decision_ref:
                    usage["decision_" + payment["kind"]] += payment["units"]
        kind = proof["kind"]
        # Funding may include a fee/rounding buffer, but never enlarges the grant.
        if kind == "payout":
            _check_payout(row, current, amount, usage)
            require(not row["settlement_tx"] or row["settlement_tx"] == tx, "结算哈希不一致")
        if kind == "refund":
            project_fees[tx] = proof["fee_shannons"]
            spent = usage["refund"] + usage["payout"] + amount + sum(project_fees.values())
            require(row["terminal"] and usage["funding"] >= spent,
                    "退款缺少终止决议或对应转入凭证")
        require(not usage["refund"] or kind == "refund", "已发生退款，请核对资助轮次")
        return _append(conn, history, "receipt", actor, dict(
            group=group, topic=topic, wallet_ref=wallet_ref, wallet=page["wallet"], decision_ref=decision_ref,
            recipient_source=recipient_source, beneficiary=beneficiary, proof=proof, reason=_reason(reason)))


def void(store, *, actor, revision, target, reason):
    """Keep original proof and append a correction. No compensating transfer is made."""
    with store.transaction() as conn:
        history = validate(conn)
        require(history and history[-1]["id"] == revision, "请重载最新台账")
        active = _active(history)
        require(target in active, "没有可撤销的凭证")
        if active[target]["proof"]["kind"] == "funding":
            require(not any(x["group"] == active[target]["group"] and x["proof"]["kind"] == "refund"
                            for x in active.values()), "请先核对关联的退款记录")
        return _append(conn, history, "void", actor, dict(target=target, reason=_reason(reason)))


def _amount(units):
    whole, fraction = divmod(abs(units), _SHANNONS)
    sign = "-" if units < 0 else ""
    return f"{sign}{whole}.{fraction:08d}".rstrip("0").rstrip(".")


def snapshot(conn, topic):
    """Committee-only. Show subtotals for evidenced outputs; unknown is not zero."""
    require(isinstance(topic, str) and re.fullmatch(r"[1-9][0-9]{0,17}", topic), "主题编号无效")
    group = payment_guard.round_id(topic)
    history = validate(conn)
    out = dict(topic_id=topic, group=group, revision="", state="not_imported", currency="CKB",
               matched_payout=None, matched_refund=None, matched_funding=None, proofs=[], sources={}, review=[],
               project_fees_ckb=None, funding_above_grant_ckb=None,
               approvals=[], transactions=[], historical_references=[])
    if not history:
        return out
    out.update(revision=history[-1]["id"], state="needs_review")
    items = [x for x in facts(conn) if x["topic"] and payment_guard.round_id(x["topic"]) == group]
    sources = {x["ref"]: x["body"] for x in items}
    out["sources"] = dict(Counter(x["kind"] for x in items))
    out["review"] = sorted({flag for x in items for flag in x["body"].get("issues", [])})
    current, totals = _current(conn), defaultdict(int)
    out["approvals"] = [dict(ref=r["ref"], week=r["body"]["week"], round=r["body"]["round"],
                             grant=_amount(r["body"]["grant_units"]), amount=_amount(r["body"]["payout_units"]),
                             current=_matches(r["body"], current))
                        for r in items if r["kind"] == "decision" and r["body"]["eligible"]]
    out["historical_references"] = [{k: r["body"].get(k) for k in
                                      ("network", "tx", "index", "asset", "amount", "matched", "floor", "talk_topic")}
                                     for r in items if r["kind"] in ("archive_output", "notice_output")]
    transactions, allocated, suspended = {}, Counter(), set()
    project_fees = {}
    for key, entry in _active(history).items():
        if entry["group"] != group:
            continue
        proof = entry["proof"]
        stale = not _matches(sources[entry["decision_ref"]], current)
        try:
            if _beneficiary(conn, entry["topic"], entry["recipient_source"], proof) != entry["beneficiary"]:
                raise LedgerError("收款依据已改变")
        except ValueError:
            stale = True
            out["review"].append("recipient_changed")
        out["proofs"].append(dict(id=key, decision_ref=entry["decision_ref"], stale=stale, **{
            k: proof[k] for k in ("tx_hash", "output_index", "network", "asset", "amount", "kind", "block_number")}))
        if stale:
            out["review"].append("source_changed")
            suspended.add(entry["decision_ref"])
        else:
            totals[proof["kind"]] += proof["units"]
            if proof["kind"] in {"payout", "refund"}:
                project_fees[proof["tx_hash"]] = proof["fee_shannons"]
            if proof["kind"] == "payout":
                allocated[entry["decision_ref"]] += proof["units"]
            # Fee and change belong to the whole transaction, independent of the number of claims.
            tx = transactions.setdefault(proof["tx_hash"], dict(
                tx_hash=proof["tx_hash"], network=proof["network"], fee_ckb=_amount(proof["fee_shannons"]),
                change_ckb=_amount(proof["change_shannons"]), change_indices=proof["change_indices"],
                output_count=proof["output_count"], matched_indices=[]))
            tx["matched_indices"].append(proof["output_index"])
    out["transactions"] = list(transactions.values())
    if project_fees:
        out["project_fees_ckb"] = _amount(sum(project_fees.values()))
    grants = {sources[a["ref"]]["grant_units"] for a in out["approvals"] if a["current"]}
    if len(grants) > 1:
        out["review"].append("grant_conflict")
    elif len(grants) == 1 and "funding" in totals:
        out["funding_above_grant_ckb"] = _amount(max(0, totals["funding"] - next(iter(grants))))
    for approval in out["approvals"]:
        ref = approval["ref"]
        row = sources[ref]
        approval.update(unmatched_ckb=None, paid_ckb=None, rounding_delta_ckb=None)
        if approval["current"] and ref not in suspended and not row["issues"]:
            # The remainder may already have been sent. This is an evidence gap only.
            expected, actual = row["payout_units"], allocated[ref]
            approval["paid_ckb"] = _amount(actual) if actual else None
            if is_rounding(expected, actual):
                approval["rounding_delta_ckb"] = _amount(actual - expected)
                approval["unmatched_ckb"] = "0"
            else:
                approval["unmatched_ckb"] = _amount(expected - actual)
        else:
            out["review"].append("approval_pending")
    out["review"] = sorted(set(out["review"]))
    for key, value in totals.items():
        out["matched_" + key] = _amount(value)
    if out["proofs"] and not out["review"]:
        out["state"] = "matched_offline"
    return out
