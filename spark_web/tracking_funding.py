"""Timeline presentation. Its manual values are never a payment or settlement input."""
import datetime as dt
import re
import sqlite3
import uuid
from decimal import Decimal

from . import execution_funds as funds, funding_evidence, funding_notices, project_tracking as tracking, tracking_review
from .timeline_funding_history import HISTORY

PRIVATE = {"funding", "funding_overrides", "funding_log", "funding_notices", "payout_report"}
STATES = ("In-Progress", "Completion", "Closure")
UNITS = {"approved": ("USD", "CKB"), "paid": ("CKB", "USD", "%")}


def _entry(key, value, unit):
    if unit not in UNITS[key]:
        raise ValueError("请选择有效的金额单位")
    amount = funds._units(value, "金额", usd=unit != "CKB")
    if unit == "%" and amount > 10000:
        raise ValueError("已发放比例不能超过 100%")
    return dict(value=_number(value), unit=unit)


def _number(value):
    return format(Decimal(value), "f").rstrip("0").rstrip(".") if "." in value else str(int(value))


def _display(value, unit):
    return format(Decimal(value), ",f") + ("" if unit == "%" else " ") + unit


def _field(value="", unit="", source="", *, extra="", manual=False, conflict=False):
    return dict(value=value, unit=unit, source=source, extra=extra, manual=manual,
                display=_display(value, unit) if value else "", conflict=conflict)


def _parse(key, raw, default=""):
    """Only a single, explicitly denominated amount (or USD in a USD decision field)."""
    text = str(raw).strip().upper().replace("％", "%").replace("美元", "USD")
    m = re.fullmatch(r"(USD|CKB|\$)?\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(\.\d+)?\s*(USD|CKB|%)?", text)
    if not m:
        return None
    unit = "USD" if m[1] == "$" else m[1]
    if unit and m[4] and unit != m[4]:
        return None
    try:
        return _entry(key, m[2].replace(",", "") + (m[3] or ""), unit or m[4] or default)
    except ValueError:
        return None


def capture(posts, author, topic, prior=None, *, rpc=None):
    """Index completed refreshes only. Bind each committed output to a published notice
    and the applicant's address at the time. Never call the network on page reads.
    """
    from . import chain, execution_signals as signals, receipt_retry, settlement, tracking_chain

    notices, recipients = {}, {}
    history = HISTORY.get(topic, {})
    previous = history if prior is None else prior
    pending = {}
    for post in sorted(posts, key=lambda p: int(p.get("post_number") or 0)):
        floor = int(post.get("post_number") or 0)
        user = str(post.get("username") or "").lower()
        if floor < 1 or post.get("deleted_at") or post.get("hidden") or post.get("user_deleted"):
            continue
        text = signals.applicant_text(post)
        if user == author.lower() and user:
            for address in chain.ADDRESS_RE.findall(text):
                if address.startswith("ckb1"):
                    recipients.setdefault(address, floor)
            continue
        if floor == 1 or user not in tracking.COMMITTEE_USERS:
            continue
        key = str(floor)
        digest = signals.request_digest(user + " " + text)
        cached = previous.get(key, {})
        if cached.get("digest") == digest:
            if cached.get("grant") and not cached.get("payment"):
                notices[key] = cached
                continue
            # Reviewed historical proofs bind one specific public floor. Automated
            # proofs additionally require the recipient to remain unambiguous.
            if (cached.get("chain") and (key in history or len(recipients) == 1) and
                    any(n == cached["recipient_floor"] and signals.request_digest(addr) == cached["recipient_key"]
                        for addr, n in recipients.items())):
                notices[key] = cached
                continue
        facts = funding_notices.extract(text)
        plain = funding_notices._plain(text)
        part = funding_notices._disbursement(plain)
        # A committee may publish only a percentage and a transaction hash.
        # A hash in a proposal, request, quote or planned payment is insufficient.
        if part and not facts.get("payment") and not settlement._UNCERTAIN.search(plain):
            hashes = set(re.findall(r"\b0x[0-9a-f]{64}\b", plain.lower()))
            if len(hashes) == 1 and funding_notices._TX_CONTEXT.search(plain):
                facts["payment"] = dict(tx_hash=hashes.pop(), part=part[0])
        if not facts:
            continue
        facts["digest"] = digest
        notices[key] = facts
        if not (payment := facts.get("payment")):
            continue
        if part:
            pct = re.findall(r"(?<![\d.])([0-9]{1,3}(?:\.[0-9]{1,2})?)\s*[%％]", part[1])
            if len(pct) == 1 and 0 < Decimal(pct[0]) <= 100:
                payment["percent"] = _number(pct[0])
        # Ambiguous addresses, edits and unavailable nodes require human review.
        if len(recipients) != 1 or key in history:
            continue
        address, number = next(iter(recipients.items()))
        wallets = set(chain.ADDRESS_RE.findall(text))
        if len(wallets) > 1 or (wallets and not re.search("多签|multi[ -]?sig", text, re.I)):
            continue
        # Bind the address visible at this floor, not the last one in the topic.
        pending[key, digest, number, signals.request_digest(address)] = (
            facts, address, number, next(iter(wallets), ""))
    for facts, address, number, sender in receipt_retry.batch(
            topic, "In-Progress", pending, resume=prior is not None):
        try:
            rpc = rpc or chain.ChainRPC(url=chain.DEFAULT_RPC_URL, retries=1, timeout=4)
            proof = tracking_chain.verify(rpc, facts["payment"]["tx_hash"], address, sender)
        except (chain.ChainError, OSError, ValueError, KeyError, TypeError):
            continue
        facts.update(chain=proof, recipient_key=signals.request_digest(address), recipient_floor=number)
    for key, old in previous.items():
        # Repeating a failed refresh is not a resolution of a revoked proof.
        unresolved = old.get("chain") or (old.get("recheck") and old.get("payment"))
        if key not in notices or (unresolved and not notices[key].get("chain")):
            notices.setdefault(key, {})["recheck"] = True
    return notices


def _resolution(conn, topic, meetings, row):
    cycle = tracking_review._round(tracking_review._events(row))
    values = set()
    for (_, rnd), data in funds.confirmed_records(conn, topic, meetings).items():
        if (data.get("decision") in ("通过", "有条件通过") and data.get("phase") != "in_progress"
                and not data.get("review_scene") and not data.get("past_round") and data.get("status") != "待核对"
                and (cycle == 1 or str(rnd) == str(cycle))):
            amount = _parse("approved", data.get("budget"), "USD")
            if amount:
                values.add((amount["value"], amount["unit"]))
    if len(values) == 1:
        return _field(*values.pop(), "立项决议")
    return _field(conflict=bool(values))


def _automatic(row, conn, meetings):
    topic = str(row["topic_id"])
    notes, refs, receipts = [], [], []
    ledger, errors, linked = {}, [], {}
    try:
        observed = funding_evidence.collect(topic, row)
    except (ValueError, ArithmeticError, TypeError, KeyError, AttributeError):
        observed = funding_evidence.Evidence(indexed=True, errors=["资金凭据无效，请核对原帖。"])
    notes.extend(observed.errors)
    if conn is not None:
        try:
            ledger, errors, _, _, _, linked, _ = funds._ledger(conn, topic, "", "", meetings, observed)
        except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
            notes.append("工作台拨款记录暂时无法核对。")
    # Keep full publication evidence independent of the operative funding ledger.
    # The archive supplies a baseline only before the first complete refresh.
    notices = observed.notices
    grants = {}
    grant_issue = any("立项" in e or "总额" in e for e in errors)
    if ledger.get("grant_usd"):
        grants[(ledger["grant_usd"], ledger["grant_ckb"])] = "工作台立项记录"
    disputed = bool(errors or observed.errors) or "同一期次" in ledger.get("warning", "")
    if errors:
        notes.append("工作台关联记录与发布内容或金额有差异，请核对原帖。")
    for key, notice in sorted(notices.items(), key=lambda pair: int(pair[0])):
        if notice.get("recheck"):
            notes.append(f"第 {key} 楼的原始依据已变化，请重新核对。")
            if HISTORY.get(topic, {}).get(key, {}).get("grant"):
                grant_issue = True
            else:
                disputed = True
        if int(key) in observed.grants:
            usd, ckb = notice["grant"]
            grants[_number(usd), _number(ckb)] = "委员会立项公告"
            refs.append(dict(floor=int(key), label="立项公告"))
        if not notice.get("payment") and notice.get("warning"):
            notes.append(f"第 {key} 楼的资金信息不完整，请核对。")
    approved, paid = _field(), _field()
    total = ""
    if len(grants) == 1:
        (usd, total), source = next(iter(grants.items()))
        approved = _field(usd, "USD", source, extra=_display(total, "CKB"), conflict=grant_issue)
    elif grants or grant_issue:
        approved = _field(conflict=True)
        notes.append("立项总额待核，请查看立项原文。")
    elif conn is not None and ledger:
        approved = _resolution(conn, topic, meetings, row)

    # The transaction, not the number of notices, identifies one transfer.
    # Never infer CKB from percentages or include an unspent reservation.
    by_hash, ambiguous = observed.by_hash, observed.ambiguous
    if ambiguous:
        notes.append("同一期次或同一交易有冲突，相关款项暂未合计。")
    received, percents = {}, []
    for tx, (floor, notice) in by_hash.items():
        payment, proof = notice["payment"], notice.get("chain")
        announced = payment.get("amount", "")
        display = _display(announced, "CKB") if announced else ""
        source, status = "公告", "未核验"
        if proof:
            actual = funds._units(proof["amount"], "收款输出", positive=True)
            source = f"区块 {proof['block']} · 输出 " + "、".join(map(str, proof["outputs"]))
            display = _display(proof["amount"], "CKB")
            if tx in ambiguous or notice.get("recheck"):
                status = "待核"
            else:
                status = "已核"
                received[tx] = actual
                if payment.get("percent"):
                    percents.append(Decimal(payment["percent"]))
                if announced and Decimal(announced) != Decimal(proof["amount"]):
                    status = "金额不符"
                    display += " · 公告 " + _display(announced, "CKB")
                if linked.get(tx, actual) != actual:
                    disputed = True
                    notes.append(f"第 {floor} 楼工作台金额与收款输出不同，合计采用链上数量。")
                ref = dict(floor=notice["recipient_floor"], label="收款地址")
                if ref not in refs:
                    refs.append(ref)
        if status != "已核":
            disputed = True
        receipts.append(dict(tx_hash=tx, floor=floor, display=display, status=status, source=source))
    for tx, amount in linked.items():
        if tx not in by_hash:
            receipts.append(dict(tx_hash=tx, floor=None, display=_display(funds._ckb(amount), "CKB"),
                                 status="未核验", source="工作台记录"))
            disputed = True
    amount = sum(received.values())
    balance = funds._units(ledger.get("paid_ckb", "0"), "工作台累计")
    if amount:
        pct = sum(percents)
        extra = f"{pct}%" if len(percents) == len(received) and pct <= 100 else ""
        if balance > amount:
            disputed = True
            notes.append("工作台记录高于链上已核合计，请检查未关联的付款。")
        if total and amount > funds._units(total, "立项总量"):
            disputed = True
            notes.append("链上已核合计超过立项总量。")
        paid = _field(funds._ckb(amount), "CKB", "链上收款输出", extra=extra, conflict=disputed)
        notes.append("按交易哈希去重，仅合计已核实的收款输出，不含找零、手续费及多签入金。")
    elif balance and not notices and "funding_notices" not in row and not errors:
        paid = _field(funds._ckb(balance), "CKB", "工作台记录 · 未核验", conflict=True)
    else:
        paid["conflict"] = disputed
    if disputed:
        notes.append("有金额差异或未核验的记录，请检查逐笔明细。")
    held = funds._units(ledger.get("reserved_ckb", "0"), "工作台预留")
    if held and held + balance > amount:
        notes.append("工作台另有已批未付记录，请核对拨款进度。")
    if (row["current_status"] == "In-Progress" and row.get("actual_amount_source") == "ongoing_projects.distributed"
            and row.get("actual_amount") not in ("", None)):
        raw = row["actual_amount"]
        notes.append(f"Notion 已发放（仅供核对） · {str(raw)[:100]}")
        value = _parse("paid", raw)
        if value and paid["value"] and value["unit"] == paid["unit"] and value["value"] != paid["value"]:
            notes.append("Notion 与本次读取结果不同，未采用 Notion 数值。")
    return dict(approved=approved, paid=paid, references=refs, notes=notes, receipts=receipts), total


def _exceeds(approved, paid, total):
    if not paid["value"] or not approved["value"]:
        return False
    if paid["unit"] == approved["unit"]:
        return Decimal(paid["value"]) > Decimal(approved["value"])
    return bool(paid["unit"] == "CKB" and total and Decimal(paid["value"]) > Decimal(total))


def _final_view(row, stage, projects, can_review):
    from . import tracking_payouts

    peers = tracking_payouts.peers_for(row, projects)
    view = tracking_payouts.project(row, peers, _field)
    agreed = not stage or stage == row["current_status"]
    overrides = [p for p in peers if "paid" in (p.get("funding_overrides") or {})]
    editable = can_review and agreed
    if not agreed:
        view["notes"].append("看板与时间线分类不同，请先刷新核对。")
        view["paid"]["conflict"] = True
    if len(peers) > 1 or view["round_id"] != str(row["topic_id"]):
        view["notes"].append(f"与 #{view['round_id']} 同轮的公示和报告共用发放明细，仅统计一次。")
    if overrides:
        # Never silently move, merge or overwrite existing per-topic manual entries.
        own = overrides[0] is row
        if own or len(overrides) == 1:
            owner = overrides[0]
            value = owner["funding_overrides"]["paid"]
            if view["paid"]["display"]:
                view["notes"].append(f"已发放自动读取值 {view['paid']['display']} · {view['paid']['source']}")
            view["paid"] = _field(**_entry("paid", value["value"], value["unit"]), source="时间线手填",
                                  manual=True, conflict=not agreed)
            if not own:
                view["notes"].append(f"手填记录来自 #{owner['topic_id']}，请在该主题编辑或恢复。")
        editable = editable and own
        if len(overrides) > 1:
            if not own:
                view["paid"] = _field()
            view["paid"]["conflict"] = True
            view["reset_only"] = True
            view["notes"].append("同轮有多份手填记录，请到原主题核对后分别恢复。")
    elif view["reset_only"]:
        editable = False
    view["verified_count"] = sum(r["status"] == "已核" for r in view["receipts"])
    view["editable"] = editable
    if editable:
        view["version"] = tracking_review._key([peers, stage, view])
    return view


def presentation(row, stage, *, conn=None, meetings=(), can_review=False, projects=()):
    if row.get("current_status") not in STATES or not re.fullmatch("[1-9][0-9]{0,17}", str(row.get("topic_id"))):
        return None
    if row["current_status"] in ("Completion", "Closure"):
        return _final_view(row, stage, projects, can_review)
    agreed = not stage or stage == row["current_status"]
    view, total = _automatic(row, conn, meetings)
    if not agreed:
        view["notes"].append("看板与时间线分类不同，请先刷新核对。")
    for key, value in (row.get("funding_overrides") or {}).items():
        item = _entry(key, value["value"], value["unit"])
        if view[key]["display"]:
            label = "批准" if key == "approved" else "已发放"
            view["notes"].append(f"{label}自动读取值 {view[key]['display']} · {view[key]['source']}")
        differs = bool(view[key]["value"] and view[key]["unit"] == item["unit"] and
                       Decimal(view[key]["value"]) != Decimal(item["value"]))
        view[key] = _field(**item, source="时间线手填", manual=True, conflict=differs)
    if _exceeds(view["approved"], view["paid"], "" if view["approved"]["manual"] else total):
        view["paid"]["conflict"] = True
        view["notes"].append("已发放超过批准金额，请核对手填值及来源。")
    view["verified_count"] = sum(r["status"] == "已核" for r in view["receipts"])
    view["editable"] = bool(can_review and agreed)
    if view["editable"]:
        view["version"] = tracking_review._key([row, stage, view, total])
    return view


@tracking._serial
def decide(data, actor, store, board):
    if not actor or not isinstance(data, dict) or set(data) != {"topic_id", "version", "changes"}:
        raise ValueError("请提交单个项目的金额修改")
    changes = data["changes"]
    if not isinstance(changes, dict) or not changes or changes.keys() - UNITS.keys():
        raise ValueError("请指定要修改的金额项")
    state = tracking.load(for_update=True)
    topic = str(data["topic_id"])
    row = next((r for r in state["projects"] if str(r["topic_id"]) == topic), None)
    stage = tracking._board_posts(board() or {})[1].get(topic, "")
    from . import legacy
    with store.read_snapshot() as conn:
        meetings = legacy.decision_meetings(conn)
        view = row and presentation(row, stage, conn=conn, meetings=meetings,
                                    can_review=True, projects=state["projects"])
        if not view or not view["editable"] or data["version"] != view["version"]:
            raise tracking_review.Conflict("项目或金额来源已变化，请刷新后重新核对")
        final = row["current_status"] in ("Completion", "Closure")
        if final and "approved" in changes:
            raise ValueError("已完成或已关停的项目仅可核对已发放金额")
        if view.get("reset_only") and changes != {"paid": None}:
            raise ValueError("此记录仅支持恢复自动读取")
        before = row.get("funding_overrides", {})
        after = before.copy()
        for key, item in changes.items():
            if item is None:
                after.pop(key, None)
            elif isinstance(item, dict) and set(item) == {"value", "unit"}:
                after[key] = _entry(key, item["value"], item["unit"])
            else:
                raise ValueError("请填写数值和单位，或选择恢复自动读取")
        if after == before:
            raise ValueError("没有金额变更")
        if not final:
            auto, total = _automatic(row, conn, meetings)
            approved, paid = (after.get(k, auto[k]) for k in UNITS)
            if after and _exceeds(approved, paid, "" if "approved" in after else total):
                raise ValueError("已发放超过同单位的批准金额，请一并核对两项")
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        row["funding_overrides"] = after
        row.setdefault("funding_log", []).append(dict(id=uuid.uuid4().hex, user=actor, at=now,
                                                       before=before, after=after))
        state["updated_at"] = now
        tracking.save(state)
    return state
