"""Private offline cross-check. No network, no in-place imports, no automatic corrections."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import check_upgrade as upgrade, migrate_history as migration


def fingerprint(args):
    paths = [args.package, *(args.backup / n for n in (upgrade.DB, *upgrade.FILES))]
    for folder in (args.talk, args.proofs):
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("需要离线资料目录")
        paths.extend(sorted(folder.glob("*.json")))
    total = sha256()
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError("资料缺失或路径不是常规文件")
        total.update(path.name.encode() + b"\0" + sha256(path.read_bytes()).digest())
    return total.hexdigest()


def talk_inputs(directory, observed):
    from spark_web import forum_intake
    from spark_web.grant_history import GRANTS, REVIEWED_THROUGH
    from tools.reconcile_history import load_object
    checks, sources = {}, defaultdict(list)
    for group, record in GRANTS.items():
        for ref in record["refs"]:
            sources[ref["topic_id"]].append(ref)
    for t in sorted(REVIEWED_THROUGH, key=int):
        path = directory / (t + ".json")
        if not path.exists():
            checks[t] = dict(status="missing")
            continue
        try:
            topic = load_object(path)
            rows = forum_intake._collect({}, topic, t, observed)
            highest = max(map(int, rows))
            changed = []
            for r in sources[t]:
                item = rows.get(str(r["floor"]), {})
                if not item or item.get("restricted") or str(item["post_id"]) != str(r["post_id"]) or (
                        item["digest"] != r["digest"] or forum_intake.checksum(item["username"]) != r["author_digest"]):
                    changed.append(r["floor"])
            checks[t] = dict(status="changed" if changed or highest != REVIEWED_THROUGH[t] else "checked",
                             floors=changed, highest=highest, posts=len(rows), gaps=highest-len(rows),
                             references=len(sources[t]), restricted=sum(i["restricted"] for i in rows.values()))
        except (KeyError, TypeError, ValueError, OSError):
            checks[t] = dict(status="invalid")
    return checks


def money(text):
    """Parse only explicit units. Do not infer a currency for bare amounts."""
    from spark_web import ledger_import
    text = ledger_import.clean(text).replace(r"\$", "$")
    result = ledger_import.money(text)
    if result:
        return result
    # Some older pages state both USD and a fixed allocation in parentheses.
    values = {}
    for match in re.finditer(r"(?<![\w.,])([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]+))?\s*(USDI|USDT|USD|CKB)\b",
                             text, re.I):
        value = ledger_import.money(match[0])
        if not value or values.keys() & value.keys():
            return {}
        values.update(value)
    return values


def totals(receipts):
    seen, groups = set(), defaultdict(Counter)
    for item in receipts:
        key = item["tx_hash"], item["output"]
        if key in seen:
            raise ValueError("同一输出重复出现")
        seen.add(key)
        if item["status"] == "recipient":
            groups[item["topic_id"]][item["unit"]] += Decimal(item["value"])
    return {t: {u: format(n, "f") for u, n in row.items()} for t, row in groups.items()}


def crosscheck(item, approved, paid):
    flags = []
    for key, source in (("total_funding", approved), ("distributed", paid)):
        if item.get(key):
            compared = set(item[key]) & set(source)
            if not compared:
                flags.append(key + "_not_comparable")
            for unit in sorted(compared):
                if Decimal(item[key][unit]) != Decimal(source[unit]):
                    flags.append(key + "_different_" + unit)
    return flags


def reconcile(db, report, tracking, board, talk, receipts):
    from spark_web import (fund_ledger, fund_review, history_query, ledger_import, payment_guard,
                           project_tracking, storage, tracking_review)
    from spark_web.grant_history import GRANTS
    facts = fund_ledger.facts(db)
    projects, base = history_query._projects(db, "", "all")
    missing, hints = history_query._unassigned(db, report["history"]["unassigned"])
    topics = {r["topic_id"] for r in projects}
    statuses = project_tracking._board_posts(board)[1]
    tracked = {str(p["topic_id"]) for p in tracking["projects"]}
    view = tracking_review.preview(tracking, board, conn=db, include_funds=True)
    seen = {str(r["topic_id"]): r for r in view["projects"]}
    if len(seen) != len(tracked) or not tracked <= topics:
        raise ValueError("时间线有遗漏")
    batch = fund_review.view(db)
    wallet = {payment_guard.round_id(t): v for t, v in batch["projects"].items()}
    if len(wallet) != len(batch["projects"]):
        raise ValueError("同轮钱包重复")
    claims = defaultdict(list)
    for item in receipts:
        claims[item["topic_id"]].append(item)
    paid = totals(receipts)
    count, decisions, rows = Counter(), [], []
    txs = defaultdict(set)
    for receipt in receipts:
        txs[receipt["tx_hash"]].add(receipt["topic_id"])
    for fact in facts:
        kind, raw, topic = fact["kind"], fact["body"], fact["topic"]
        if topic:
            topics.add(topic)
        if kind in ("decision", "async"):
            decisions.append(dict(topic=topic, kind=kind, week=raw.get("week"), eligible=raw.get("eligible"),
                                  ref=storage.checksum(fact["ref"])[:16]))
        if not fact["ref"].startswith("notion/"):
            continue
        count[raw["kind_name"]] += 1
        record = dict(kind=raw["kind_name"], topic=topic, flags=list(raw["issues"]),
                      ref=storage.checksum(["project", fact["ref"][7:]]) if kind == "project_page"
                      else storage.checksum(fact["ref"])[:16])
        if raw.get("tx"):
            record["tx_candidates"] = sorted(txs[raw["tx"]])
            if not record["tx_candidates"]:
                record["flags"].append("outside_receipt_set")
        for key in ("amount", "total_funding", "funding_amount", "distributed"):
            text = raw.get("fields", {}).get(key)
            if text:
                record[key] = money(text)
                if not record[key]:
                    record["flags"].append(key + "_unparsed")
        rows.append(record)
    pages = {s["ref"] for s in rows if s["kind"] in ledger_import.PAGES and not s["topic"]}
    if pages != {p["page_id"] for p in missing}:
        raise ValueError("未归属项目页索引不一致")
    grouped = defaultdict(list)
    for t in sorted(topics | set(talk) | set(wallet) | set(claims), key=int):
        raw = seen.get(t, {})
        check = raw.get("stage_check", {})
        grouped[payment_guard.round_id(t)].append(dict(
            topic=t, tracked=raw.get("current_status"), board=statuses.get(t), effective=check.get("effective"),
            stage_notes=check.get("reasons", []), view=raw.get("funds_summary", {}).get("state"),
            talk=talk.get(t, {}).get("status", "not_sampled")))
    rounds = []
    for group, members in grouped.items():
        grant = GRANTS.get(group, {})
        notes = []
        evidence = {u.upper(): grant[u] for u in ("ckb", "usdi", "usdt", "usd") if grant.get(u)}
        if grant.get("note"):
            notes.append(grant["note"])
        if any(talk.get(t, {}).get("status") != "checked" for t in grant.get("topics", ())):
            notes.append("公开资料未覆盖或有变更，原批仅供回查")
            evidence = {}
        if not grant:
            notes.append("本次无独立立项抓件")
        elif grant.get("kind") == "unknown":
            notes.append("未确认正式立项，不能按零处理")
        if any(x["status"] != "recipient" for x in claims[group]):
            notes.append("部分付款缺少收款人或完整凭证，实收仅列已核小计")
        if grant.get("kind") == "grant" and not claims[group]:
            notes.append("本批未找到对应付款输出")
        if any(m["stage_notes"] for m in members):
            notes.append("阶段来源有差异")
        allocated = wallet.get(group, {})
        if evidence.get("CKB") and allocated.get("grant_ckb") and (
                Decimal(evidence["CKB"]) != Decimal(allocated["grant_ckb"])):
            notes.append("登记额度与原批固定量不同")
        matches = [s for s in rows if s["topic"] and payment_guard.round_id(s["topic"]) == group]
        for s in matches:
            s["flags"].extend(crosscheck(s, evidence, paid.get(group, {})))
        counts = Counter(x["status"] for x in claims[group])
        flows = {}
        for name in ("funding", "paid", "advances", "refund", "unassigned"):
            flow = allocated.get(name, {})
            if flow.get("count"):
                flows[name] = {u: flow[u] for u in ("ckb", "usdi", "count") if u in flow}
        rounds.append(dict(round_id=group, members=members, grant=grant.get("kind", "not_sampled"),
                           references=[f'{r["topic_id"]}/{r["floor"]}' for r in grant.get("refs", [])],
                           approval=evidence, conflict=grant.get("conflict", False),
                           settlement=grant.get("settlement", {}), confirmed_subtotal=paid.get(group),
                           receipts=counts, flows=flows, observations=notes,
                           notion=len(matches), decisions=sum(bool(r["topic"]) and
                               payment_guard.round_id(r["topic"]) == group for r in decisions)))
    scope = dict(**base, **hints, unassigned=len(missing), rounds=len(rounds),
                 topics=sum(len(r["members"]) for r in rounds), notion=count, decisions=len(decisions),
                 talk=Counter(t["status"] for t in talk.values()), receipts=Counter(r["status"] for r in receipts),
                 wallet_groups=len(wallet), ledger_issues=Counter(i["status"] for i in batch["issues"]),
                 references=sum(t.get("references", 0) for t in talk.values()))
    return dict(scope=scope, rounds=rounds, receipts=receipts, talk=talk, notion=rows, decisions=decisions,
                unassigned=[dict(ref=r["page_id"], reason=r["reason"],
                                 candidate=(r["candidate"] or {}).get("topic_id")) for r in missing])


def run(args, root):
    before = fingerprint(args)
    state = root / "copy"
    state.mkdir()
    check = migration.run(args, state)
    from spark_web import forum_intake, history_store, storage
    from tools import public_receipts
    data = history_store.read_package(args.package, args.sha256)
    batch = root / "funds"
    batch.mkdir()
    for k, v in data["funds"].items():
        (batch / (k + ".json")).write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    observed = forum_intake._time(args.observed)
    talk = talk_inputs(args.talk, observed)
    receipts = public_receipts.verify(args.proofs, batch)
    tracking, board = (json.loads((state / p).read_text(encoding="utf-8-sig"))
                       for p in ("project_tracking.json", "spark_project_cache.json"))
    with storage.Store().read_snapshot() as db:
        result = reconcile(db, check, tracking, board, talk, receipts)
    if len(result["notion"]) != len(data["rows"]) or before != fingerprint(args):
        raise ValueError("资料发生变化或来源计数不同")
    result["scope"].update(transactions=len(data["funds"]["capture"]["transactions"]),
                           tables=len(data["tables"]), pages=len(data["pages"]), restored=check["restored"],
                           retry=check["retry"], historical_audits=check["original_audits"])
    result.update(inputs=before, observed=args.observed, package=args.sha256, schema="spark.offline.coverage.v1")
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("backup", "package", "talk", "proofs"):
        p.add_argument(name, type=Path)
    p.add_argument("--observed", required=True, help="Upper time bound of the captured Talk material, with timezone")
    p.add_argument("--sha256", required=True)
    p.add_argument("--private-output", type=Path, required=True)
    p.set_defaults(incomplete=False)
    args = p.parse_args()
    dest = args.private_output.resolve()
    if any(dest.is_relative_to(f.resolve()) for f in (ROOT, args.backup, args.package.parent, args.talk, args.proofs)):
        p.error("报告必须在仓库和输入资料目录之外")
    sys.addaudithook(migration.offline)
    with tempfile.TemporaryDirectory() as folder:
        report = run(args, Path(folder).resolve())
    with os.fdopen(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as output:
        json.dump(report, output, sort_keys=True, ensure_ascii=False, indent=2)
    print(json.dumps(report["scope"], sort_keys=True))
