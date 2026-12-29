"""Build a deterministic, non-posting evidence register from a frozen source set."""
from collections import Counter, defaultdict
from decimal import Decimal
import html
import re

from . import business_records, decision_store, execution_funds, funding_evidence, ledger_proof
from . import payment_guard, tracking_payouts
from .fund_ledger import require
from .storage import checksum
from .timeline_funding_history import HISTORY
from .timeline_payout_history import REPORTS

PAGES = ("completed_projects", "ongoing_projects")
KINDS = {*PAGES, "transactions", "fund_allocations", "fund_usage", "adjustments"}
_HASH = re.compile(r"(?<![0-9a-z])0x[0-9a-f]{64}(?![0-9a-z])", re.I)
_MONEY = re.compile(r"(0|[1-9][0-9]{0,23}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,7})(?:\.([0-9]{1,18}))?\s*(CKB|USDI|USDT|USD)", re.I)


def clean(value):
    return html.unescape(re.sub(r"</?(?:b|i|strong|u|em)>", "", str(value or ""))).strip()


def money(text):
    """Exact amounts only. Do not strip punctuation to repair badly grouped thousands."""
    result = {}
    for part in clean(text).split("+"):
        m = _MONEY.fullmatch(part.strip())
        if not m:
            return {}
        amount, fraction, asset = m.groups()
        asset = asset.upper()
        if asset in result or len(fraction or "") > {"CKB": 8, "USD": 2}.get(asset, 18):
            return {}
        result[asset] = amount.replace(",", "") + ("." + fraction if fraction else "")
    return result


def _hash(value):
    tokens = {h.lower() for h in _HASH.findall(clean(value))}
    if len(tokens) != 1:
        return ""
    tx = tokens.pop()
    return tx if int(tx, 16) else ""


def _wallet(value):
    candidates = set(re.findall(r"(?i)(?<![a-z0-9])ckb1[a-z0-9]+", clean(value)))
    if len(candidates) != 1:
        return ""
    try:
        return ledger_proof.canonical_address("mainnet", candidates.pop())
    except ValueError:
        return ""


def _units(amount):
    try:
        return ledger_proof._units(amount, 8)
    except ValueError:
        return None


def _row(ref, kind, topic="", **body):
    return dict(ref=ref, kind=kind, topic=str(topic or ""), body=body)


def _resolve(fields, tracked):
    value = clean(fields.get("topic_id"))
    url = clean(fields.get("proposal_url"))
    linked = business_records.meeting_topic({"main_post_url": url})
    if (url and not linked) or (value and linked and value != linked):
        return "", ["topic_conflict"]
    topic = value or linked
    if not topic:
        return "", ["missing_topic"]
    if topic not in tracked:
        return "", ["unknown_topic"]
    return topic, []


def _notion(rows, tables, tracked):
    meta = {t["source_id"]: t for t in tables}
    require(len(meta) == len(tables) and set(t["kind"] for t in tables) == KINDS, "数据源缺失或重复")
    counts = Counter(r["source_id"] for r in rows)
    require(set(counts) <= set(meta) and all(counts[k] == t["count"] for k, t in meta.items()),
            "数据源计数不符，可能漏页")
    require(len({r["row_id"] for r in rows}) == len(rows), "重复来源行")
    pages = {r["row_id"]: r for r in rows if r["kind"] in PAGES}
    for kind in ("fund_usage", "adjustments"):
        require(Counter(t["parent_id"] for t in tables if t["kind"] == kind) == Counter(pages.keys()),
                "项目内联表缺失或重复")
    for t in tables:
        yield _row("table/" + t["source_id"], "table", kind_name=t["kind"], parent=t["parent_id"], count=t["count"])
    wallets = {k: _wallet(r["fields"].get("wallet")) for k, r in pages.items()}
    topics = {k: _resolve(r["fields"], tracked) for k, r in pages.items()}
    wallet_count = Counter(wallets.values())
    topic_count = Counter(payment_guard.round_id(v[0]) for v in topics.values() if v[0])
    for row in rows:
        kind, rid, parent, f = (row[k] for k in ("kind", "row_id", "parent_id", "fields"))
        table = meta[row["source_id"]]
        require((kind, parent) == (table["kind"], table["parent_id"]), "来源与项目归属不符")
        issues = []
        wallet, topic, tx = "", "", ""
        if not any(str(v or "").strip() for v in f.values()):
            issues.append("blank")
        if kind in PAGES:
            topic, flags = topics[rid]
            issues.extend(flags)
            wallet = wallets[rid]
            if topic and topic_count[payment_guard.round_id(topic)] > 1:
                issues.append("multiple_pages")
            if wallet and wallet_count[wallet] > 1:
                issues.append("shared_wallet")
            if kind == "ongoing_projects" and topic and tracked[topic]["current_status"] != "In-Progress":
                issues.append("status_mismatch")
            if kind == "completed_projects" and topic and tracked[topic]["current_status"] not in ("Closure","Completion"):
                issues.append("status_mismatch")
        if kind == "fund_allocations":
            wallet = _wallet(f.get("wallet"))
            if wallet and wallet_count[wallet] != 1:
                issues.append("allocation_mapping")
        if kind in (*PAGES, "fund_allocations") and not wallet:
            issues.append("wallet_invalid")
        if kind in ("adjustments", "fund_usage"):
            topic = topics[parent][0]
            if not topic and "blank" not in issues:
                issues.append("unlinked_parent")
        if kind in ("transactions","fund_usage") and "blank" not in issues:
            tx = _hash(f.get("title"))
            if not tx:
                issues.append("missing_or_ambiguous_hash")
        amounts = money(f.get("amount"))
        if kind in ("transactions","fund_usage","fund_allocations") and not amounts and "blank" not in issues:
            issues.append("amount_unresolved")
        # Keep original business fields in the private rehearsal only. No team contacts or signed media URLs.
        allowed = ("title","topic_id","proposal_url","amount","status","wallet","date","type","purpose",
                   "reason","adjustment","total_funding","distributed","funding_amount","start_date",
                   "completion_date","expected_completion")
        fields = {k: f[k] for k in allowed if k in f}
        yield _row("notion/" + rid, "project_page" if kind in PAGES else kind, topic,
                   table=row["source_id"], parent=parent, kind_name=kind, fields=fields,
                   raw_digest=checksum(row.get("raw", f)), wallet=wallet, amounts=amounts, tx=tx, issues=issues)


def _decisions(conn):
    meetings = decision_store.read(conn)
    require(meetings is not None, "需要已建立的决议基线")
    for i, meeting in enumerate(meetings):
        for j, row in enumerate(meeting.get("resolutions", [])):
            topic = business_records.meeting_topic(row)
            week = business_records.date_week(meeting.get("date"))
            number = business_records.round_number(row.get("round"))
            grant, payout = _units(row.get("grant_ckb")), _units(row.get("payout_ckb"))
            eligible = False
            if (meeting.get("id") and not meeting.get("automatic") and topic and week and number and grant
                    and row.get("funding_action") in {"approve", "all"} and payout
                    and row.get("decision") in {"同意拨款","通过并结项","部分通过并结项","关停并部分拨款"}):
                try:
                    eligible = _units(execution_funds.calculate(row)) == payout
                except (ValueError, TypeError, KeyError):
                    pass
            tx = _hash(row.get("settlement_tx"))
            yield _row(f"minutes/{i}/{j}", "decision", topic, meeting_id=meeting.get("id"),
                       meeting_digest=checksum(meeting), row_digest=checksum(row), week=week, round=number,
                       decision=row.get("decision"), budget=row.get("budget"), grant_units=grant,
                       payout_units=payout, eligible=eligible, tx=tx, settlement_tx=tx,
                       terminal=row.get("decision") in {"完成","关闭","通过并结项","部分通过并结项","关停并部分拨款"},
                       issues=["invalid_settlement"] if row.get("settlement_tx") and not tx else [])
    for key, topic, week, outcome, fingerprint in conn.execute(
            "SELECT id,topic_id,week,outcome,fingerprint FROM async_minutes"):
        yield _row(f"async/{key}", "async", topic, week=week, outcome=outcome, fingerprint=fingerprint)
    for key, topic, week, floor, basis in conn.execute(
            "SELECT id,topic_id,reply_week,published_floor,basis_json FROM review_drafts WHERE published_floor>0"):
        yield _row(f"published/{key}", "published", topic, week=week, floor=floor, digest=checksum(basis))


def _history(tracked):
    for group, report in REPORTS.items():
        peers = [r for t,r in tracked.items() if payment_guard.round_id(t) == group]
        row = tracked.get(group, {})
        _, changed = tracking_payouts._evidence(row, peers) if row else ({}, True)
        changed = changed or row.get("current_status") != report["status"]
        yield _row("report/" + group, "report", group, digest=checksum(report), status=report["status"],
                   issues=["changed_evidence"] if changed else [])
        for i, item in enumerate(report["payments"]):
            matched = item["match"] and not changed
            yield _row(f"output/{group}/{i}", "archive_output", group,
                       network=item["chain"], tx=item["tx_hash"].lower(), index=item["index"], asset=item["unit"],
                       amount=item["value"], matched=matched, block=item["block"], digest=checksum(item),
                       talk_topic=item["topic_id"], floor=item["floor"], indirect=bool(item.get("indirect")),
                       issues=[] if matched else ["changed_evidence" if changed else "recipient_unknown"])
    for topic in set(HISTORY) | {t for t,r in tracked.items() if "funding_notices" in r}:
        evidence = funding_evidence.collect(topic, tracked.get(topic, {}))
        for floor, entry in evidence.notices.items():
            tx = entry.get("payment", {}).get("tx_hash", "").lower()
            proof = entry.get("chain") or {}
            indexes = proof.get("outputs", [])
            matched = bool(proof and len(indexes) == 1 and not evidence.errors
                           and tx not in evidence.ambiguous and not entry.get("recheck"))
            yield _row(f"notice/{topic}/{floor}", "notice_output" if tx else "notice", topic,
                       floor=floor, digest=checksum(entry), grant=entry.get("grant"), network="ckb",
                       amount=proof.get("amount"), tx=tx, asset="CKB", matched=matched,
                       index=indexes[0] if len(indexes)==1 else None,
                       issues=["notice_pending"] if tx and not matched else [])


def _bindings(wallets, tracked, items):
    """Pinned operator-reviewed project mappings, independent of any Notion row."""
    seen, accounts = set(), set()
    for draft in wallets:
        topic = draft["topic_id"]
        group = payment_guard.round_id(topic)
        address = ledger_proof.canonical_address("mainnet", draft["wallet"])
        require(topic in tracked and group not in seen and address not in accounts, "重复或未知项目多签")
        require(isinstance(draft.get("source"), str) and draft["source"].strip()
                and isinstance(draft.get("reviewer"), str) and draft["reviewer"].strip()
                and re.fullmatch("[a-f0-9]{64}", draft.get("source_digest", "")), "缺少独立的钱包核对依据")
        seen.add(group)
        accounts.add(address)
        issues = set()
        for item in items:
            if item["kind"] != "project_page":
                continue
            same = payment_guard.round_id(item["topic"]) == group
            same_wallet = item["body"]["wallet"] == address
            if same != same_wallet:
                issues.add("wallet_conflict")
        yield _row("wallet/" + topic, "wallet", topic, wallet=address,
                   source=draft["source"], source_digest=draft["source_digest"],
                   reviewer=draft["reviewer"], issues=sorted(issues))


def build(conn, tracking, rows=None, tables=None, links=(), wallets=()):
    projects = tracking["projects"]
    tracked = {str(r["topic_id"]): r for r in projects}
    require(len(tracked) == len(projects) and all(re.fullmatch("[1-9][0-9]*", t) for t in tracked))
    items = [_row("project/" + t, "project", t, name=r.get("name"), status=r["current_status"],
                  proposal_url=r.get("proposal_url"), digest=checksum(r)) for t,r in tracked.items()]
    if rows is not None or tables is not None:
        require(rows is not None and tables is not None, "缺少配套数据源")
        items.extend(_notion(rows, tables, tracked))
    items.extend(list(_bindings(wallets, tracked, items)))
    items.extend(_decisions(conn))
    items.extend(_history(tracked))
    for link in links:
        tx = _hash(link["hash"])
        require(tx and tx == _hash(link["url"]), "正文链接不一致")
        items.append(_row("link/" + link["page_id"] + "/" + tx, "page_link",
                          tx=tx, page=link["page_id"], issues=["link_only"]))
    return sorted(items, key=lambda item: item["ref"])


def reconcile(items):
    """Compare observed facts only. A hash without an output remains unresolved."""
    by_tx = defaultdict(list)
    for row in items:
        if row["body"].get("tx"):
            by_tx[row["body"]["tx"]].append(row)
    result, issues = {}, Counter()
    for kind in ("transactions","fund_usage","page_link","archive_output","notice_output"):
        group = [r for r in items if r["kind"] == kind and r["body"].get("tx")]
        result[kind] = dict(rows=len(group), distinct_hashes=len({r["body"]["tx"] for r in group}))
    for tx, refs in by_tx.items():
        kinds = Counter(r["kind"] for r in refs)
        if kinds["transactions"] and kinds["fund_usage"]:
            issues["cross_table_hashes"] += 1
        if kinds["fund_usage"] > 1:
            issues["repeated_usage_hashes"] += 1
        proofs = [r for r in refs if r["kind"] in ("archive_output","notice_output")]
        for row in refs:
            if row["kind"] != "fund_usage":
                continue
            if not proofs:
                verdict = "no_archive"
            elif len(proofs) > 1:
                verdict = "multiple_references"
            else:
                proof = proofs[0]["body"]
                amount = row["body"]["amounts"]
                if not proof["matched"]:
                    verdict = "recipient_unknown"
                elif not amount or len(amount) != 1:
                    verdict = "missing_or_mixed_amount"
                elif proof["asset"] not in amount:
                    verdict = "different_currency"
                elif Decimal(amount[proof["asset"]]) != Decimal(proof["amount"]):
                    verdict = "different_amount"
                elif not row["topic"]:
                    verdict = "unlinked_project"
                elif payment_guard.round_id(row["topic"]) != payment_guard.round_id(proofs[0]["topic"]):
                    verdict = "different_project"
                else:
                    verdict = "consistent_reference"
            issues["usage_" + verdict] += 1
    original = {tx for tx, group in by_tx.items()
                if any(r["kind"] in {"transactions","fund_usage","page_link"} for r in group)}
    saved = {tx for tx, group in by_tx.items()
             if any(r["kind"] in {"archive_output","notice_output"} for r in group)}
    overlap = dict(external=len(original), archived=len(saved), matched=len(original & saved),
                   external_only=len(original-saved), archived_only=len(saved-original))
    return dict(overlap=overlap, kinds=dict(Counter(r["kind"] for r in items)),
                flags=dict(Counter(f for r in items for f in r["body"].get("issues", ()))),
                hashes=result, comparisons=dict(issues), automatic_payments=0)
