"""In-progress grants. A confirmed public notice fixes both totals for the project's lifetime.

Amounts are integer USD cents and shannons throughout. Only the original totals are
a percentage base. No market quote or proposal budget enters this calculation.
"""
from __future__ import annotations

import json
import re

from . import funding_notices, settlement

_SHANNONS = 100_000_000
_PARTIAL = {"部分通过并结项", "关停并部分拨款"}
_TERMINAL = _PARTIAL | {"通过并结项", "关停项目", "关停且不再拨款"}
_APPROVING = {"approve", "all"}
_BUDGET = re.compile(r"(?:(USD|\$)\s*)?([0-9]{1,9}(?:\.[0-9]{1,2})?)\s*(USD|%|％)?", re.I)
_PRINTED_AMOUNT = re.compile(
    r"(?<![0-9.,])([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(\.[0-9]+)?\s*"
    r"(USD|美元|CKB)(?![a-z]|\s*(?:/|per\b))", re.I)


def _units(value, label, *, usd=False, positive=False):
    places = 2 if usd else 8
    if not isinstance(value, str) or not re.fullmatch(
            rf"[0-9]{{1,{9 if usd else 21}}}(?:\.[0-9]{{1,{places}}})?", value):
        raise ValueError(f"请核对{label}，请填写非负数，最多 {places} 位小数")
    whole, _, fraction = value.partition(".")
    amount = int(whole + fraction.ljust(places, "0"))
    if positive and not amount:
        raise ValueError(f"{label}须大于零")
    return amount


def _ckb(value):
    whole, fraction = divmod(value, _SHANNONS)
    return f"{whole}.{fraction:08d}".rstrip("0").rstrip(".")


def _totals(row):
    usd = _units(row.get("grant_usd"), "立项总额（USD）", usd=True, positive=True)
    ckb = _units(row.get("grant_ckb"), "立项总量（CKB）", positive=True)
    return usd, ckb


def _balances(row):
    return (_units(row.get("paid_ckb"), "已发放 CKB 数量"),
            _units(row.get("reserved_ckb"), "已批准未发放 CKB 数量"))


def calculate(row):
    """Return a canonical CKB amount, ignoring any payout supplied by the client."""
    action = row.get("funding_action")
    if action not in _APPROVING:
        return ""
    source = row.get("grant_source")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("请核对并填写已发布的立项通知依据")
    usd, ckb = _totals(row)
    paid, reserved = _balances(row)
    available = ckb - paid - reserved
    if available < 0:
        raise ValueError("已发放和已批准未发放的合计超过立项总量")
    budget = row.get("budget", "")
    if action == "all":
        if budget or row.get("decision") in _PARTIAL:
            raise ValueError("全部结算由系统计算，请勿另填比例或金额")
        return _ckb(available)  # Fully paid projects can still complete.
    match = _BUDGET.fullmatch(budget.strip()) if isinstance(budget, str) else None
    if not match or match[1] and match[3]:
        raise ValueError("请明确填写占立项总额的百分比或本次 USD 金额，最多两位小数")
    numerator = _units(match[2], "本次拨款", usd=True, positive=True)
    denominator = 10000 if match[3] in ("%", "％") else usd
    # Round down once, at the smallest transferable unit. Final settlement
    # uses the exact balance and therefore also settles any rounding residue.
    amount = ckb * numerator // denominator
    if numerator > denominator or not 0 < amount <= available:
        raise ValueError("本次拨款须至少 0.00000001 CKB 且不得超过尚未批准的额度")
    if row.get("decision") in _PARTIAL and amount >= available:
        raise ValueError("部分拨款须少于尚未批准的余额，请核对结项或关停决议")
    return _ckb(amount)


def confirmed_records(conn, topic, meetings=None):
    """Collapse revisions by week and round. A manual resolution replaces its host copy."""
    from . import business_records, legacy

    topic = str(topic)
    records = {}
    # A later empty record withdraws the active resolution when a round
    # is reopened. Published commitments are restored separately below.
    for week, opinions in conn.execute(
            """SELECT week,opinions FROM async_minutes WHERE id IN
               (SELECT MAX(id) FROM async_minutes WHERE topic_id=? GROUP BY week)
               AND outcome <> ''""", (topic,)):
        saved = json.loads(opinions)
        row = saved.get("resolution")
        if row and saved.get("confirmed_by"):
            records[week, business_records.round_number(row.get("round"))] = row
    if meetings is None:
        meetings = legacy.load_data().get("meetings", ())
    for meeting in meetings:
        if meeting.get("automatic"):
            continue
        week = business_records.date_week(meeting.get("date"))
        for row in meeting.get("resolutions") or ():
            if week and business_records.meeting_topic(row) == topic:
                records[week, business_records.round_number(row.get("round"))] = row
    return records


def _terms(row):
    return tuple(row.get(k, "") for k in ("review_scene", "decision", "funding_action", "budget",
                                         "milestone_id", "request_floor", "payout_ckb"))


def _published_receipt(row, context, body):
    # A legacy note may mention a transfer that the published response never confirmed.
    # Only the separately recorded evidence for a published settlement counts as paid.
    proof = context.get("settlement_receipt")
    if not proof or not settlement.applicable(row):
        return {}
    if proof != settlement.receipt(row):
        raise ValueError("交易凭据与结项记录不一致")
    fixed = context.get("fixed_funding") or context.get("fixed_decision")
    if fixed and (fixed not in body or proof["tx_hash"] not in fixed.lower()):
        raise ValueError("已发布的结项资金段与交易凭据不一致")
    return proof


def _check_printed(text, usd, ckb):
    """An edited amount is cause to check the original, never a new source of authority."""
    for match in _PRINTED_AMOUNT.finditer(text.replace("*", "").replace("\u00a0", " ")):
        is_usd = match[3].upper() != "CKB"
        raw = match[1].replace(",", "") + (match[2] or "")
        try:
            amount = _units(raw, "通知金额", usd=is_usd)
        except ValueError:
            return False
        if amount != (usd if is_usd else ckb):
            return False
    return True


def _published(conn, topic, warnings, errors, evidence):
    """Use linked publications and committee evidence. Neither votes nor drafts are payments."""
    from .business_records import round_number as normalize_round

    published = {}
    receipts = {}
    payments = {}
    locked = {}
    notices = {}
    history = conn.execute("SELECT value FROM meta WHERE key=?", ("execution_history:" + topic,)).fetchone()
    if history:
        for event in json.loads(history[0]).get("events", ()):
            if event.get("funding_notice") and not event.get("applicant") and event["floor"] > 1:
                notices[event["floor"]] = event["funding_notice"]

    for floor, when, data, body in conn.execute(
            """SELECT published_floor,reply_week,basis_json,draft_content FROM review_drafts
               WHERE topic_id=? AND published_floor IS NOT NULL ORDER BY published_floor""", (topic,)):
        try:
            # A linked record and a forum observation of the same floor are
            # one source. Modern receipts always use the original validation.
            observed = notices.pop(floor, None)
            basis = json.loads(data or "{}")
            context = basis.get("draft_context") or {}
            grant = context.get("approval") or {}
            if grant.get("confirmed") is True:
                pair = _totals(dict(grant_usd=grant["amount"], grant_ckb=grant["ckb_total"]))
                locked.setdefault(pair, f"https://talk.nervos.org/t/{topic}/{floor}")
                if not _check_printed(body, *pair):
                    errors.append(f"第 {floor} 楼立项通知正文与核定总额不一致，请核对发布版本")
                else:
                    evidence.append(f"#{floor} 已核定立项通知 · {grant['amount']} USD / {grant['ckb_total']} CKB")
            payment = (context.get("materials") or {}).get("payment") or {}
            if payment:
                tx = payment.get("tx_hash", "").lower()
                if payment.get("currency") != "CKB" or not re.fullmatch(r"0x[0-9a-f]{64}", tx):
                    warnings.append("存在非 CKB 或缺少交易凭据的付款，请核对累计实付")
                else:
                    raw = payment["amount"]
                    if "," in raw and not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,8})?", raw):
                        raise ValueError
                    amount = _units(raw.replace(",", ""), "实际付款", positive=True)
                    if payments.setdefault(tx, amount) != amount:
                        errors.append("同一笔交易关联了不同的已付金额，请核对付款通知")
                    if (not _check_printed(body, None, amount)
                            or set(re.findall(r"0x[0-9a-f]{64}", body.lower())) - {tx}):
                        errors.append(f"第 {floor} 楼打款通知与金额或交易记录不一致，请核对发布版本")
                    else:
                        evidence.append(f"#{floor} 打款通知 · {_ckb(amount)} CKB")
            row = basis.get("resolution") or {}
            if floor > 1 and not (grant or payment or row.get("review_scene")):
                linked = funding_notices.extract(body)
                if observed and linked and observed != linked:
                    warnings.append(f"第 {floor} 楼原帖与关联稿资金信息不同，未自动采用，请核对")
                elif linked or observed:
                    notices[floor] = observed or linked
            if row.get("review_scene") and (row.get("funding_action") in _APPROVING
                                            or row.get("decision") in _TERMINAL):
                key = when, normalize_round(row.get("round"))
                try:
                    proof = _published_receipt(row, context, body)
                except (AttributeError, KeyError, TypeError, ValueError):
                    errors.append(f"第 {floor} 楼结项付款凭据与已发布内容或决议不一致，请核对交易")
                    proof = {}
                if key in published and (_terms(row) != _terms(published[key])
                                         or proof != receipts.get(key, {})):
                    errors.append("同一轮已发布的拨款记录不一致，请核对楼层关联")
                    continue
                published[key] = row
                if proof:
                    receipts[key] = proof
        except (KeyError, AttributeError, TypeError, ValueError):
            warnings.append(f"第 {floor} 楼缺少可核验的资金依据，请人工核对")
    return published, locked, payments, receipts, notices


def _legacy_evidence(notices, payments, receipt_hashes, warnings, errors, evidence):
    """Rebuild old grants only from explicit public totals and unique CKB receipts."""
    grants, by_hash, by_part = {}, {}, {}
    for floor, item in sorted(notices.items()):
        try:
            if item.get("warning"):
                warnings.append(f"第 {floor} 楼{item['warning']}")
            if item.get("grant"):
                usd, ckb = item["grant"]
                pair = _totals(dict(grant_usd=usd, grant_ckb=ckb))
                grants.setdefault(pair, floor)
                evidence.append(f"#{floor} 历史立项通知 · {usd} USD / {ckb} CKB")
            if item.get("payment"):
                payment = item["payment"]
                tx = payment["tx_hash"]
                amount = _units(payment["amount"], "通知实付", positive=True)
                if not re.fullmatch(r"0x[0-9a-f]{64}", tx):
                    raise ValueError
                by_hash.setdefault(tx, set()).add(amount)
                by_part.setdefault(payment["part"], set()).add(tx)
                evidence.append(f"#{floor} 历史打款通知 · {_ckb(amount)} CKB")
        except (KeyError, TypeError, ValueError, AttributeError):
            warnings.append(f"第 {floor} 楼历史资金记录不完整，请核对")
    ambiguous = {tx for group in by_part.values() if len(group) > 1 for tx in group}
    if ambiguous:
        warnings.append("同一期次有多笔历史打款通知，未自动合计，请核对累计实付")
    for tx, amounts in by_hash.items():
        if len(amounts) != 1 or tx in payments and payments[tx] not in amounts:
            errors.append("同一笔交易关联了不同的已付金额，请核对付款通知")
        elif tx not in receipt_hashes and tx not in ambiguous:
            payments.setdefault(tx, next(iter(amounts)))
    return grants


def _round_order(key):
    week, number = key
    return week, int(number) if re.fullmatch("[0-9]{1,12}", number) else 0


def _ledger(conn, topic, week, round_number, meetings):
    from .business_records import round_number as normalize_round

    topic = str(topic)
    current = week, normalize_round(round_number)
    records = confirmed_records(conn, topic, meetings)
    warnings, errors, evidence = [], [], []
    published, locked, payments, receipts, notices = _published(conn, topic, warnings, errors, evidence)
    records.update(published)
    # The short reply and report share a single (week, round). A transaction
    # announced again is still one transfer. Do not add the edited round's own
    # payment to its pre-review balances.
    seen = set()
    for key, proof in receipts.items():
        tx = proof["tx_hash"]
        amount = _units(proof["amount"], "结项实付", positive=True)
        if tx in seen:
            errors.append("同一笔结项交易关联了不同的评审轮次，请核对")
        seen.add(tx)
        if payments.get(tx, amount) != amount:
            errors.append("同一笔交易关联了不同的已付金额，请核对付款通知")
        if key != current:
            payments.setdefault(tx, amount)
    before = len(payments)
    grants = _legacy_evidence(notices, payments, seen, warnings, errors, evidence)
    paid = sum(payments.values())
    committed = 0
    prior = []
    for key in sorted(records, key=_round_order):
        row = records[key]
        if not row.get("review_scene"):
            if row.get("decision") in ("同意拨款", "通过评审 + 同意拨款"):
                warnings.append("旧纪要含拨款决定，请核对已付和已批准未付金额")
            continue
        if key != current:
            prior.append((key, row))
        if row.get("funding_action") not in _APPROVING:
            continue
        try:
            locked.setdefault(_totals(row), row["grant_source"])
            if key == current:
                continue
            settled, held = _balances(row)
            payout = _units(calculate(row), "已确认的拨款")
            # Manually verified prior transfers may not have separate published
            # notices. The pre-review paid balance plus this receipt is a floor,
            # not an extra installment on top of the transaction sum.
            paid = max(paid, settled + (payout if key in receipts else 0))
            # Each confirmation carries the pre-approval balances. Previously
            # approved installments stay reserved until confirmed paid.
            committed = max(committed, settled + held) + payout
        except (KeyError, ValueError):
            errors.append("历史拨款记录缺少立项或余额依据，请核对原纪要")
    # A manually verified total or modern approval outranks historical text.
    # Never convert an old schedule or a percentage into a fixed grant.
    if locked:
        if grants.keys() - locked.keys():
            warnings.append("历史通知与已核定总额不同，保留核定金额，请核对原帖")
    elif len(grants) == 1:
        pair, floor = next(iter(grants.items()))
        locked[pair] = f"https://talk.nervos.org/t/{topic}/{floor}"
    elif grants:
        warnings.append("历史立项通知总额不一致，请核对原帖后填写")
    result = dict(grant_usd="", grant_ckb="", grant_source="",
                  funding_evidence="\n".join(dict.fromkeys(evidence)),
                  legacy_paid_only=len(payments) > before and not committed,
                  paid_ckb=_ckb(paid), reserved_ckb=_ckb(max(committed - paid, 0)))
    if len(locked) > 1:
        errors.append("已发布立项通知或历史拨款记录中的固定总额不一致，请核对原始记录")
    elif locked:
        (usd, ckb), source = next(iter(locked.items()))
        result.update(grant_usd=f"{usd // 100}.{usd % 100:02d}".rstrip("0").rstrip("."),
                      grant_ckb=_ckb(ckb), grant_source=source)
        if max(paid, committed) > ckb:
            errors.append("累计已付或已批款项超过立项总量，请核对原始记录")
    else:
        warnings.append("未找到已核对的立项通知，请按发布原文补录固定总额和累计发放情况")
    result["warning"] = "。".join(dict.fromkeys(errors + warnings))
    return result, errors, prior, records.get(current), current in published, payments, receipts.get(current, {})


def snapshot(conn, topic, *, week="", round_number="", meetings=None):
    """Read only. Supply the edited week and round to exclude its own reservation."""
    result = _ledger(conn, topic, week, round_number, meetings)[0]
    if result.pop("legacy_paid_only"):
        result["reserved_ckb"] = ""
        result["warning"] = "。".join(filter(None, (result["warning"],
            "已按历史打款通知去重汇总，请核对累计实付并填写已批未付金额，无则填 0")))
    elif result["paid_ckb"] == result["reserved_ckb"] == "0":
        # A zero lower bound is not evidence of zero payments. Never prefill
        # a full award as available merely because no receipts were imported.
        result.update(paid_ckb="", reserved_ckb="")
        result["warning"] = "。".join(filter(None, (result["warning"],
            "未找到已确认的发放或拨款记录，请核对实付及已批未付金额，无则填 0")))
    return result


def validate_snapshot(conn, topic, row, *, week="", meetings=None):
    """Recheck the ledger in the writer's transaction. Never authorize from a vote."""
    from .business_records import round_number

    current = week, round_number(row.get("round"))
    view, errors, prior, original, published, payments, posted = _ledger(conn, topic, *current, meetings)
    later = any(before.get("funding_action") in _APPROVING and _round_order(key) > _round_order(current)
                for key, before in prior) if week else False
    if row.get("funding_action") not in _APPROVING:
        if original and original.get("funding_action") in _APPROVING and (published or later):
            raise ValueError("该拨款已发布或已有后续审批，不能取消或移除")
        return
    payout = calculate(row)
    if errors:
        raise ValueError(errors[0])
    if view["grant_ckb"] and _totals(row) != _totals(view):
        raise ValueError("USD 和 CKB 总额必须与已发布的立项通知一致")
    if row.get("payout_ckb") and row["payout_ckb"] != payout:
        raise ValueError("本次拨款计算结果已变化，请重新核对")
    proof = settlement.receipt(row)
    if published and proof != posted:
        raise ValueError("已发布的结项付款凭据不可添加、撤销或更换，请核对原始记录")
    if proof and not published and proof["tx_hash"] in payments:
        raise ValueError("该交易已用于本项目的其他付款，请勿重复记录结项发放")
    # Editing last month's wording must not re-authorize that installment or
    # compare its historical balances against payments made since then.
    if original and original.get("review_scene") and _terms(original) == _terms(row) and (
            _balances(original) == _balances(row)):
        return
    if published:
        raise ValueError("已发布的拨款决议不可重复审批或改动金额")
    for _, before in prior:
        if before.get("decision") in _TERMINAL:
            raise ValueError("项目已有结项或关停决议，请核对原纪要")
        if before.get("funding_action") in _APPROVING and (
                row.get("milestone_id") and row["milestone_id"] == before.get("milestone_id")
                or row.get("request_floor") and row["request_floor"] == before.get("request_floor")):
            raise ValueError("该期次或申请已经批准拨款，请勿重复审批")
    if later:
        raise ValueError("后续已有拨款决议，请保留历史金额与期次")
    paid, reserved = _balances(row)
    seen_paid, seen_reserved = _balances(view)
    if paid < seen_paid or reserved < seen_reserved:
        raise ValueError("实付或已批准未发放金额与已有记录冲突，请刷新并核对")


def _manual_index(meetings, *, strict):
    from . import business_records

    rows = {}
    for meeting in meetings:
        week = business_records.date_week(meeting.get("date"))
        for row in meeting.get("resolutions") or ():
            if not isinstance(row, dict):
                continue  # Legacy shape. The meeting schema is validated by the caller.
            topic = business_records.meeting_topic(row)
            current = (topic, week, business_records.round_number(row.get("round")))
            if strict and row.get("review_scene") and (not topic or not week or meeting.get("automatic")):
                raise ValueError("执行评审需关联有效的主帖和手动纪要日期")
            if strict and current in rows and (row.get("review_scene") or rows[current].get("review_scene")):
                raise ValueError("同周同轮的执行评审重复，请核对主帖和轮次")
            rows[current] = row
    return {key: row for key, row in rows.items() if row.get("review_scene")}


def validate_meetings(conn, before, after):
    """Guard raw meeting edits, deletion and replacement of all manual minutes.

    Check both the previous state and the proposed history. Otherwise two new
    records in a single import could independently approve the same balance.
    """
    old = _manual_index(before, strict=False)
    proposed = _manual_index(after, strict=True)
    for topic, week, number in old.keys() - proposed.keys():
        validate_snapshot(conn, topic, {"round": number}, week=week, meetings=before)
    history = {}
    terminal = set()
    for key in sorted(proposed, key=lambda k: (k[0], _round_order(k[1:]))):
        topic, week, _ = key
        row = proposed[key]
        previous = old.get(key, {})
        earlier = history.setdefault(topic, [])
        paying = row.get("funding_action") in _APPROVING
        if paying and topic in terminal:
            raise ValueError("已结项或已关停的项目不能再导入新的拨款决议")
        if previous != row:
            validate_snapshot(conn, topic, row, week=week, meetings=before)
            if paying and earlier and _terms(row) != _terms(previous):
                validate_snapshot(conn, topic, row, week=week, meetings=earlier)
        if row.get("decision") in _TERMINAL:
            terminal.add(topic)
        earlier.append(dict(date=week, resolutions=[row]))
