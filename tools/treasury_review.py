"""Reconcile public treasury outpoints against an optional, offline reference.

No server access, Notion token, registry edits, posting or payment permissions.
The local reference labels addresses and supplies comparisons, never discovery.
"""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    # The CLI needs constants, never the workbench's live .env or database.
    _original = os.environ.get("SPARK_DATA_DIR")
    _isolated = tempfile.TemporaryDirectory()
    os.environ["SPARK_DATA_DIR"] = _isolated.name

from spark_web import history_reconciliation as history, ledger_import, payment_guard
from tools import source_archive as archive, source_chain as chain, treasury_attribution, treasury_evidence as evidence

if __name__ == "__main__":
    if _original is None:
        os.environ.pop("SPARK_DATA_DIR")
    else:
        os.environ["SPARK_DATA_DIR"] = _original

MAIN = chain.TREASURY
ASSETS = ("CKB", "USDI")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def units(cell):
    return history._units(cell)


def number(value, asset):
    return ("-" if value < 0 else "") + history._decimal(abs(value), history._PLACES[asset])


def money(counts):
    return {a.lower(): number(counts[a], a) for a in ASSETS}


def display(counts):
    return " + ".join(f"{Decimal(number(counts[a], a)):,f} {a}" for a in ASSETS if a in counts) or "—"


def same_amount(left, right):
    a, b = ledger_import.money(left), ledger_import.money(right)
    return bool(a and a.keys() == b.keys() and all(Decimal(a[k]) == Decimal(b[k]) for k in a))


def _key(row, field):
    raw = row.get(field)
    if not isinstance(raw, str):
        return None
    if field == "wallet":
        return ledger_import._wallet(raw)
    return ledger_import._hash(raw)


def index(rows, field, exceptions):
    result = defaultdict(list)
    invalid = False
    for n, row in enumerate(rows, 1):
        try:
            key = _key(row, field)
        except ValueError:
            key = None
        if not key:
            invalid = True
            exceptions.append(f"{field} 第 {n} 行缺少有效的完整标识，未参与匹配。")
            continue
        result[key].append(row)
        if len(result[key]) == 2:
            exceptions.append(f"参考表重复 {key}，请核对原始行。")
    return result, invalid


def compare(row, old, enabled, invalid=False):
    if not enabled:
        return "未对照", ""
    if not old:
        return ("待核", "原表含无法匹配的标识") if invalid else ("新增", "")
    if len(old) != 1:
        return "待核", "参考表存在重复记录"
    before = old[0]
    if "topic_id" in row and before.get("topic_id") not in ("", None):
        topic = str(before["topic_id"])
        if (not re.fullmatch("[1-9][0-9]{0,17}", topic) or not row.get("topic_id")
                or payment_guard.round_id(topic) != payment_guard.round_id(row["topic_id"])):
            return "待核", "原表主题与钱包归属不一致 " + topic
    changes = []
    for key, label in (("amount", "金额"), ("day", "日期"), ("direction", "方向"),
                       ("refund", "回流"), ("balance_ckb", "余额 CKB")):
        if key not in row or (key in ("refund", "balance_ckb") and key not in before):
            continue
        value = before.get(key)
        equal = row[key] == value or (key in ("amount", "refund") and same_amount(row[key], value))
        if equal:
            continue
        changes.append((label, str(value or "空")))
    if not changes:
        return "保留", ""
    return ("改" + changes[0][0] if len(changes) == 1 else "多项差异",
            "、".join(k + "原值 " + v for k, v in changes))


def _reference(ref, expected):
    if ref is None:
        check(expected is None, "未提供参考表")
        return {}
    check(ref.get("schema") == "spark.treasury-reference.v1" and ref.get("network") == "ckb"
          and history._address(ref.get("treasury")) == MAIN, "参考表版本、网络或主钱包不一致")
    check(isinstance(expected, str) and expected.strip() and ref.get("source") == expected,
          "参考表来源不符，请核对原页面或批次标识")
    for field in ("wallets", "projects", "transactions"):
        check(isinstance(ref.get(field), list) and all(isinstance(r, dict) for r in ref[field]),
              "参考表缺失或结构不正确 " + field)
    groups, names = set(), {}
    for item in ref["wallets"]:
        addr = history._address(item.get("wallet"))
        topic = item.get("topic_id")
        check(isinstance(topic, str) and re.fullmatch("[1-9][0-9]{0,17}", topic)
              and all(isinstance(item.get(k), str) and item[k].strip() for k in ("name", "source")),
              "钱包需要主题、名称和依据")
        group = payment_guard.round_id(topic)
        check(addr != MAIN and addr not in names and group not in groups and chain._is_multi(addr),
              "项目多签、轮次或归属冲突")
        groups.add(group)
        names[addr] = item
    return names


def review(ledger, reference=None, *, expected=None, talk_fetch=None):
    """Accept only source_chain.collect output freshly recomputed from the archive."""
    check(ledger["schema"] == "spark.public-chain.v1" and ledger["network"] == "ckb"
          and not ledger["issues"] and ledger["summary"]["complete_within_scope"]
          and all(w["verified"] for w in ledger["wallets"].values()), "公开抓件未核平，暂停生成汇总")
    labels = _reference(reference, expected)
    ref = reference or {}
    exceptions = []
    old_projects, invalid_projects = index(ref.get("projects", []), "wallet", exceptions)
    old_tx, invalid_tx = index(ref.get("transactions", []), "tx_hash", exceptions)
    # Separate business evidence from original table rows. A new row may have
    # a confirmed purpose, and an existing row may still need investigation.
    annotations = {}
    notes_input = ref.get("annotations", [])
    check(isinstance(notes_input, list), "用途说明格式错误")
    for note in notes_input:
        check(isinstance(note, dict), "用途说明格式错误")
        key = history._txid(note.get("tx_hash"))
        check(key and key not in annotations and note.get("kind") in ("exchange", "other")
              and all(isinstance(note.get(k), str) and note[k].strip() for k in ("purpose", "source")),
              "用途说明需要独立哈希、类型、说明和依据")
        annotations[key] = note
    wallets = ledger["wallets"]
    main = wallets[MAIN]
    candidates = set(wallets) - {MAIN}
    unmatched = candidates - labels.keys()
    for addr in sorted(labels.keys() - candidates):
        exceptions.append("参考钱包未在本次主钱包历史中发现 " + addr)
    proofs = treasury_attribution.verify(ledger, {w: labels[w] for w in labels if w in candidates}, talk_fetch)
    topics = {}
    unresolved = unmatched | {w for w in candidates if proofs.get(w, {}).get("status") != "已核实"}
    flows = defaultdict(lambda: defaultdict(Counter))
    totals = defaultdict(Counter)
    transactions = []
    balance = token_balance = fees = exchange = exchange_count = 0
    hashes = set(main["hashes"])
    check(len(hashes) == main["expected"] == len(main["hashes"]), "主钱包交易数不符")
    for tx in sorted(hashes, key=lambda t: (ledger["transactions"][t]["block"], t)):
        row = ledger["transactions"][tx]
        check(row["tx_hash"] == tx and not row["issues"] and row.get("beijing_date"),
              "交易缺少有效区块时间或含未决差异 " + tx)
        sent = row["source"] == MAIN
        delta = sum(c["capacity"] for c in row["outputs"] if c["address"] == MAIN) - sum(
            c["capacity"] for c in row["inputs"] if c["address"] == MAIN)
        balance += delta
        fee = row["fee_shannons"] if sent else 0
        fees += fee
        selected, notes, amounts = [], [], Counter()
        for cell in row["outputs"]:
            if (cell["address"] == MAIN) == sent:
                continue  # treasury change or output belonging to a third party
            peer = cell["address"] if sent else row["source"]
            role = ("funding" if sent else "refund") if peer in candidates else "external"
            asset = cell["asset"]
            qty = units(cell)
            amounts[asset] += qty
            if asset == "USDI":
                token_balance += -qty if sent else qty
            if role != "external":
                flows[peer][role][asset] += qty
                totals[role][asset] += qty
                name = "未确认多签" if peer in unresolved else labels[peer]["name"]
                notes.append("To " + name if sent else "Return to Main Wallet (from " + name + ")")
            selected.append(dict(index=cell["index"], peer=peer, asset=asset, amount=cell["amount"],
                                 capacity_shannons=cell["capacity"], kind=role if peer not in unresolved else "candidate"))
        check(len({o["index"] for o in selected}) == len(selected), "重复输出")
        check(delta == (-1 if sent else 1) * sum(o["capacity_shannons"] for o in selected) - fee,
              "主钱包净额与逐输出不符")
        orig = old_tx.pop(tx, [])
        prior_note = str(orig[0].get("purpose") or "") if len(orig) == 1 else ""
        direction = ("out" if selected else "self") if sent else "in"
        annotation = annotations.pop(tx, None)
        if annotation:
            check(selected and all(o["kind"] == "external" for o in selected), "外部用途与项目转账冲突")
            if annotation["kind"] == "exchange":
                check(not sent and set(amounts) == {"CKB"}, "兑换只统计主钱包收到的 CKB")
                exchange += amounts["CKB"]
                exchange_count += 1
        external = any(o["kind"] == "external" for o in selected)
        purpose_status, pending = evidence.purpose(
            external, annotation, prior_note, any(o["peer"] in unresolved for o in selected))
        label = (" / ".join(dict.fromkeys(notes)) or (annotation or {}).get("purpose") or prior_note
                 or ("主钱包内部整理" if not selected else "用途待核"))
        provenance = ((annotation or {}).get("source") or ("项目多签地址对照" if notes else
                      "仅据原表备注，未独立核验" if prior_note else ""))
        if pending:
            exceptions.append(f"{row['beijing_date']} · {display(amounts)} · {purpose_status} {tx}")
        item = dict(tx_hash=tx, block=row["block"], day=row["beijing_date"], direction=direction,
                    amount=display(amounts), purpose=label, original_purpose=prior_note,
                    purpose_source=provenance, purpose_status=purpose_status, purpose_pending=pending, high_fee=fee >= 10**8,
                    outputs=selected, delta_ckb=number(delta, "CKB"), fee_ckb=number(fee, "CKB"))
        item["action"], item["old"] = compare(item, orig, reference is not None, invalid_tx)
        # Direction and quantity are observations, not evidence of business purpose.
        if (any(o["peer"] in unresolved for o in selected) or len({o["peer"] for o in selected}) > 1
                or not selected):
            item["action"] = "待核"
            exceptions.append("对手方未确认、涉及多个地址或内部整理，请逐输出核对 " + tx)
        transactions.append(item)

    check(balance == main["observed"]["capacity"] and number(token_balance, "USDI") == main["observed"]["usdi"]
          and number(fees, "CKB") == main["fees_ckb"], "主钱包余额或手续费不符")
    projects = []
    # Retain the user's reference order. New, unattributed wallets follow.
    for addr in [w for w in labels if w in candidates] + sorted(unmatched):
        account = wallets[addr]
        for kind, key in (("funding", "funding_in"), ("refund", "refund_out")):
            check(all(account["flows"][key][k] == v for k, v in money(flows[addr][kind]).items()),
                  "项目进出与主钱包逐输出不符")
        info = labels.get(addr, {})
        item = dict(wallet=addr, name=info.get("name", "未确认多签"), topic_id=info.get("topic_id"),
                    source=info.get("source"), status=info.get("status") or "—",
                    amount=display(flows[addr]["funding"]),
                    refund=display(flows[addr]["refund"]), balance_ckb=number(account["observed"]["capacity"], "CKB"))
        item["action"], item["old"] = compare(
            item, old_projects.pop(addr, []), reference is not None, invalid_projects)
        proof = proofs.get(addr, dict(status="资料缺失", reason="无可复核映射"))
        grant = evidence.commitment(proof, talk_fetch, topics)
        item.update(attribution=proof, attribution_status=proof["status"], public_commitment=grant,
                    approved=evidence.format_amounts(grant["amounts"]),
                    verified_paid=evidence.format_amounts(proof.get("paid")) if addr not in unresolved else None,
                    fees_ckb=proof.get("fees_ckb") if addr not in unresolved else None)
        if addr in unresolved:
            item["action"] = "待核"
            exceptions.append(f'多签归属{proof["status"]} · {proof["reason"]} · {addr}')
        elif item["action"] == "改金额":
            item["action"] = "入金与原表金额不同"
        if grant["status"] != "已核实" and addr not in unresolved:
            exceptions.append(f'公开批准依据{grant["status"]} · 主题 {item["topic_id"]}')
        projects.append(item)
    for key in sorted(annotations):
        exceptions.append("本次主钱包未见该用途说明对应的交易 " + key)
    for key in sorted(set(old_tx) | set(old_projects)):
        exceptions.append("仅见于参考表，请核对范围，不自动删除 " + key)
    for kind, key in (("funding", "funding_out"), ("refund", "refund_in")):
        check(all(main["flows"][key][k] == v for k, v in money(totals[kind]).items()),
              "主钱包与各项目合计不符")
    net = totals["funding"].copy()
    net.subtract(totals["refund"])
    covered = bool(candidates) and set(labels) == candidates and not unresolved
    summary = dict(balance_ckb=number(balance, "CKB"), balance_usdi=number(token_balance, "USDI"),
                   annotated_exchange_ckb=number(exchange, "CKB") if exchange_count else None,
                   annotated_exchange_count=exchange_count,
                   fees_ckb=number(fees, "CKB"), high_fee_count=sum(t["high_fee"] for t in transactions),
                   unmapped_wallets=len(unresolved), attribution=dict(Counter(p["attribution_status"] for p in projects)),
                   purposes=dict(Counter(t["purpose_status"] for t in transactions)),
                   funding=money(totals["funding"]) if covered else None,
                   refund=money(totals["refund"]) if covered else None, net=money(net) if covered else None,
                   transactions=dict(Counter(r["action"] for r in transactions)),
                   projects=dict(Counter(r["action"] for r in projects)))
    return dict(schema="spark.treasury-review.v2", reference_label=str(ref.get("label") or ""),
                block_ceiling=ledger["block_ceiling"], source=expected or "",
                treasury=MAIN, summary=summary, exceptions=exceptions, projects=projects,
                transactions=transactions, posting_allowed=False, payment_authorized=False)


def compare_previous(ledger, previous, reference=None, *, expected=None, talk_fetch=None):
    """Derive old values only from an earlier, replayed public observation."""
    _reference(reference, expected)
    prior = review(previous)
    ceiling = previous["block_ceiling"]
    check(ledger["block_ceiling"] >= ceiling, "当前批次早于参考批次")
    # Old outputs may have been spent since. Spend pointers and live balances
    # can change, but a transaction's actual outputs, inputs and time cannot.
    fields = ("block", "block_timestamp_ms", "inputs", "outputs", "fee_shannons")
    for tx, old in previous["transactions"].items():
        current = ledger["transactions"].get(tx)
        check(current and all(current.get(k) == old.get(k) for k in fields),
              "历史交易消失或内容变化，需要核对两个批次 " + tx)
    # Metadata helps identify projects, but may not override observed amounts.
    ref = dict(reference or dict(schema="spark.treasury-reference.v1", network="ckb",
                                 source="archive", treasury=MAIN, wallets=[]))
    previous_notes = index(ref.get("transactions", []), "tx_hash", [])[0]
    ref["label"] = f"与上次采集区块 {ceiling:,} 比较"
    ref["projects"] = [{k: p[k] for k in ("wallet", "amount", "refund", "balance_ckb")}
                       for p in prior["projects"]]
    ref["transactions"] = []
    for row in prior["transactions"]:
        notes = previous_notes.get(row["tx_hash"], [])
        ref["transactions"].append(dict(tx_hash=row["tx_hash"], day=row["day"], amount=row["amount"],
                                        direction=row["direction"],
                                        purpose=notes[0].get("purpose") if len(notes) == 1 else ""))
    result = review(ledger, ref, expected=ref["source"], talk_fetch=talk_fetch)
    result["previous_block_ceiling"] = ceiling
    result["summary"]["additional_indexed_transactions"] = len(ledger["transactions"]) - len(previous["transactions"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Archive root with a chain/ subdirectory")
    parser.add_argument("--collect", action="store_true", help="Anonymous public GET, fresh archive only")
    parser.add_argument("--previous-archive", type=Path, help="Compare to a previous offline chain archive")
    parser.add_argument("--talk-archive", type=Path, help="Private offline archive root containing talk/")
    parser.add_argument("--reference", type=Path, help="Offline comparison JSON")
    parser.add_argument("--expect-source", help="Expected source identifier from the original page")
    parser.add_argument("--private-output", type=Path, help="New private directory outside archive")
    args = parser.parse_args()
    root = archive.private_path(args.archive)
    if args.collect:
        if (args.talk_archive or args.reference or args.expect_source or args.private_output or args.previous_archive
                or (root / "chain").exists()):
            parser.error("采集只接受全新的公开抓件目录，不读取私有对照数据")
    else:
        from tools.migrate_history import offline
        sys.addaudithook(offline)
        if not args.private_output or bool(args.reference) != bool(args.expect_source):
            parser.error("离线复核需提供新输出目录，参考表和来源标识须一同传入")
        if args.reference:
            args.reference = archive.private_path(args.reference)
        dest = archive.private_path(args.private_output)
        if dest.exists() or dest.is_relative_to(root) or not dest.parent.is_dir():
            parser.error("输出目录须在归档外，且尚未存在")
    store = archive.Archive(root / "chain", offline=not args.collect)
    ledger = chain.collect(store.fetch, workers=3)
    if ledger["issues"]:
        print(json.dumps(Counter(i["code"] for i in ledger["issues"])), file=sys.stderr)
        parser.error("抓件未核平，不生成金额或覆盖既有清单")
    if args.collect:
        print(json.dumps(ledger["summary"]))
        return
    raw = args.reference.read_bytes() if args.reference else None
    ref = archive.decode(raw) if raw is not None else None
    talk = None
    if args.talk_archive:
        talk_root = archive.private_path(args.talk_archive)
        if dest.is_relative_to(talk_root) or not (talk_root / "talk").is_dir():
            parser.error("论坛归档须已存在并与输出分离")
        talk = archive.Archive(archive.private_path(talk_root / "talk"), offline=True)
    talk_fetch = talk.fetch if talk else None
    if args.previous_archive:
        before = archive.private_path(args.previous_archive)
        if dest.is_relative_to(before):
            parser.error("输出目录须与上一次归档分离")
        prior_store = archive.Archive(before / "chain", offline=True)
        prior = chain.collect(prior_store.fetch, workers=3)
        report = compare_previous(ledger, prior, ref, expected=args.expect_source, talk_fetch=talk_fetch)
        report["previous_archive"] = prior_store.manifest(used_only=True)
    else:
        report = review(ledger, ref, expected=args.expect_source, talk_fetch=talk_fetch)
    report["talk_archive"] = talk.manifest(used_only=True) if talk else None
    report["reference_digest"] = archive.digest(raw) if raw is not None else None
    report["archive"] = store.manifest(used_only=True)
    report["capture_scope"] = ledger["summary"]
    from tools.treasury_html import render
    html = render(report).encode("utf-8")
    dest.mkdir(mode=0o700)
    archive.exclusive(dest / "review.json", json.dumps(report, ensure_ascii=False, sort_keys=True).encode())
    archive.exclusive(dest / "review.html", html)
    print(json.dumps(report["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
