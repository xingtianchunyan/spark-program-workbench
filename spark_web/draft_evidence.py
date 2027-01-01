"""Local check of the actual generated reply. Never infer a decision from a citation."""
from __future__ import annotations

from decimal import Decimal
import hashlib
import re
import unicodedata

from . import decision_guard, execution_funds, funding_evidence, payment_edits, settlement
from .meeting_agenda import OPINION_GROUP

_REVIEW = "待人工核对"
_GROUNDED = "有依据"
_UNRELATED = "不涉及"
_BREAK = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)*")
_AUTHORITY = re.compile(r"N\d+|C\d+(?:P\d+)?|[VT]\d+")
_HISTORY = re.compile(r"(?:原申请|申请额|原预算|申请人(?:申请|提出)|此前申请|"
                      r"\b(?:original (?:request|budget)|requested (?:amount|budget)|you requested)\b)", re.I)
_MONEY = re.compile(r"(?:(US\$|USD[ITC]?|CKB|\$)\s*)?([+-]?\d+(?:,\d{3})*(?:\.\d+)?)"
                    r"\s*(美元|美金|USDT|USDI|USDC|USD|CKB|\$|%|percent\b)?", re.I)
_UNITS = {"美元": "USD", "美金": "USD", "$": "USD", "US$": "USD", "PERCENT": "%"}
_NEGATION = re.compile(r"\b(?:is|are|was|were|has|have|did|does|do) (not) |(未|没有)(?=提供|完成|提交|通过|验证|列明)")
_TRANSFER = re.compile(r"(?:已经?|现已)(?:全额|实际|成功|向你|向您|将款项)?(?:支付|转账|到账|拨付|转入|打款|发放)"
                       r"|\b(?:we|committee) (?:have |has |already |just |successfully )*(?:sent|transferred|paid|disbursed)"
                       r".{0,30}(?:\d|payment|funds?|balance|grant)\b"
                       r"|\b(?:funds?|payment|grant|installment|balance) (?:was |is |has |have |been |already |now )+"
                       r"(?:sent|paid|disbursed|transferred|received)\b|0x[0-9a-f]{64}", re.I)
_CONCLUSION = re.compile(r"(?:委员会|我们)(?:已|现|决定|正式|一致|经|同意|予以|有条件)*(?P<zh>拒绝|通过|批准|暂缓)(?:该|本|此)?(?:提案|申请|立项)"
                         r"|\b(?:we|the committee) (?:have |has |now |decided to |conditionally )*"
                         r"(?P<en>accept(?:ed)?|approv(?:e|ed)|reject(?:ed)?|declin(?:e|ed)|defer(?:red)?) "
                         r"(?:your |this |the )?(?:proposal|application)\b", re.I)


def _digest(value):
    return hashlib.sha256(value.replace("\r\n", "\n").replace("\r", "\n").strip().encode()).hexdigest()


def refresh_evidence_status(context, text):
    """Only the document projection changes, never the archived basis or the reply."""
    report = context.get("evidence_review") if isinstance(context, dict) else None
    if isinstance(report, dict) and report.get("body_digest") != _digest(text):
        context["evidence_review"] = dict(needs_review=True, stale=True, rows=[
            dict(label="正文已变更", status=_REVIEW, detail="生成时的依据不再对应当前正文，请按原始材料重新核对。",
                 source_ids=[])])


def _plain(text):
    return " ".join(unicodedata.normalize("NFKC", text).translate(decision_guard._MARKUP).split()).casefold()


def _amounts(text):
    for match in _MONEY.finditer(_plain(text)):
        prefix, number, unit = match.groups()
        if not (prefix or unit):
            continue
        units = {_UNITS.get(token.upper(), token.upper()) for token in (prefix, unit) if token}
        if len(units) != 1:
            raise ValueError("草稿待核对，金额币种或比例互相矛盾")
        yield Decimal(number.replace(",", "")), units.pop()


def _check_paragraph(text, choice, budget, sources, ids, clarification):
    """Numbers in a proposal or comment never authorize a committee payment."""
    normalized = _plain(text)
    if _TRANSFER.search(decision_guard.transfer_text(normalized, clarification)):
        raise ValueError("草稿待核对，付款或交易声明须对应已核对的付款凭证")
    if choice in decision_guard._APPLICATION:
        expected = decision_guard._APPLICATION[choice]
        for m in _CONCLUSION.finditer(normalized):
            action = m["zh"] or m["en"]
            actual = ("decline" if action.startswith(("拒绝", "reject", "declin")) else
                      "defer" if action.startswith(("暂缓", "defer")) else "approve")
            if actual != expected:
                raise ValueError("草稿待核对，正文的立项结论与本轮决议不一致")
    uncertain = False
    for clause in decision_guard._PART.split(normalized):
        for value, unit in _amounts(clause):
            if unit == "%" and not (decision_guard._FUNDS.search(clause)
                                    or re.search(r"首款|尾款|中期款|领款|请款", clause)):
                continue
            if _HISTORY.search(clause) and not re.search(r"批准|核定|同意拨款|\b(?:approved|authori[sz]ed)\b", clause):
                # Original request, not a grant. Preserve both labels for the reviewer.
                if not any((value, unit) in _amounts(sources[key]["text"]) for key in ids
                           if key in ("P", "F") or key.startswith(("N", "R"))):
                    uncertain = True
                continue
            if choice in ("拒绝", "待定") and re.search(r"已批准|本次批准|批准金额|\b(?:approved|authorized)\b", clause):
                raise ValueError("草稿待核对，待定或拒绝的提案不能宣布批准金额")
            if budget and (value, unit) != budget:
                raise ValueError("草稿待核对，金额、币种或比例与本次决议不一致")
            if not budget:
                if re.search(r"本次批准|委员会批准|批准金额|\b(?:approved|authorized)\b", clause):
                    raise ValueError("草稿待核对，缺少支持正文批准金额的正式决议")
                uncertain = True
    return uncertain


def _budget(resolution):
    from .approval_notice import _usd
    raw = str(resolution.get("budget") or "").strip().replace("％", "%")
    if raw.endswith("%") and re.fullmatch(r"[0-9]+(?:[.][0-9]+)?\s*%", raw):
        return Decimal(raw[:-1].strip()), "%"
    value = _usd(raw)
    return (Decimal(value), "USD") if value else None


def _payment_check(plan, content, payment, closing):
    fields = payment_edits.fields(content)
    if closing:
        if (closing != settlement.receipt(plan["draft_basis"]["resolution"])
                or fields["hashes"] != {closing["tx_hash"].lower()}
                or fields["final"] != {Decimal(closing["amount"])}):
            raise ValueError("结项通知与本轮尾款凭证不一致")
    elif not payment_edits._matches(payment, fields):
        raise ValueError("打款通知的实际金额、期次或交易哈希与凭证不一致")
    receipt = closing or payment
    try:
        proof = funding_evidence.verified(plan["topic_id"]).get(receipt["tx_hash"].lower())
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        proof = None
    if not proof:
        return False
    if (receipt.get("currency") != "CKB" or Decimal(receipt["amount"].replace(",", "")) != Decimal(proof["amount"])
            or proof["part"] != ("final" if closing else payment.get("installment") or "first")):
        raise ValueError("实付金额、期次或币种与交易的已核收款不一致")
    return True


def _reversed(a, b):
    """Only one explicit negation, with every other word unchanged."""
    matches = list(_NEGATION.finditer(a))
    if len(matches) != 1:
        return False
    mark = matches[0]
    start, end = mark.span(1 if mark[1] else 2)
    return " ".join((a[:start] + a[end:]).split()) == b


def _supported(text, key, sources, choice):
    # A paragraph is only labelled as grounded when it reproduces the whole
    # record. Substrings can be negated, and a paraphrase requires judgment.
    if not _AUTHORITY.fullmatch(key):
        return False
    value = sources[key]["text"]
    if key.startswith("C"):
        parent = key.split("P")[0]
        vote, _, note = sources.get(parent, {}).get("text", "").partition("\n")
        if not choice or OPINION_GROUP.get(vote) != choice or not note:
            return False
        if key == parent:
            value = note
    # Technical identifiers are case-sensitive. Markdown normalization used
    # to find monetary claims must not turn API_KEY into APIKEY here.
    a, b = (" ".join(item.split()).strip("。.!！") for item in (text, value))
    if _reversed(a.casefold(), b.casefold()) or _reversed(b.casefold(), a.casefold()):
        raise ValueError("草稿待核对，正文与所引本轮依据的肯定或否定相反")
    return bool(a and a == b)


def check_evidence(plan, content, sources):
    """Check final, assembled content before the preview or any queue write."""
    context = plan["draft_context"]
    basis = plan.get("draft_basis") or {}
    resolution = basis.get("resolution") or {}
    situation = context.get("draft_situation") or {}
    record = situation.get("recorded_decision")
    approval = context.get("approval")
    payment = (context.get("materials") or {}).get("payment")
    closing = context.get("settlement_receipt")
    choice = resolution.get("decision") or record or context.get("proposal_outcome")
    if not (choice or approval or payment or closing or context.get("fixed_decision")):
        return
    if basis.get("standalone") and not (payment or approval or closing):
        return

    rows = []
    mapping = basis.setdefault("paragraph_evidence", dict(sources={}, paragraphs=[]))

    def add(label, status, detail, keys=()):
        ids = [k for k in dict.fromkeys(keys) if k in sources]
        # Keep only used references, never re-fetch them from newer records.
        for key in ids:
            mapping["sources"].setdefault(key, sources[key])
        rows.append(dict(label=label, status=status, detail=detail, source_ids=ids))

    if record and resolution.get("decision") and record != resolution["decision"]:
        raise ValueError("草稿待核对，模板结论与本轮正式决议不一致")
    fixed = context.get("fixed_decision") or ""
    decision_ids = ["D"] if "D" in sources else [
        k for k, item in sources.items() if re.fullmatch(r"C\d+", k)
        and OPINION_GROUP.get(item["text"].splitlines()[0]) == choice]
    if approval:
        if choice and choice not in ("通过", "有条件通过"):
            raise ValueError("草稿待核对，本轮决议没有批准立项")
        decision_ids = ["TERMS", *decision_ids]
        choice = "有条件通过" if approval["conditional"] else "通过"
    if payment:
        add("决议", _UNRELATED, "付款通知不产生新决议")
    else:
        supported = fixed and fixed in content and choice and decision_ids
        add("决议", _GROUNDED if supported else _REVIEW,
            (str(choice) + " · 固定决定已保留") if supported else "请核对本轮决定和正文措辞", decision_ids)

    budget = _budget(resolution)
    ambiguous_amount = False
    if payment or closing:
        verified = _payment_check(plan, content, payment, closing)
        payment_ids = ["G"] if closing else ["PAY"]
        proof = closing or payment
        add("付款凭证", _GROUNDED if verified else _REVIEW,
            "交易与本项目已核收款输出相符" if verified else "正文与所附凭证相符，尚需核对链上收款输出", payment_ids)
        add("实付金额", _GROUNDED, f"{proof['amount']} {proof['currency']} · 与所附付款记录相符", payment_ids)
    else:
        add("付款凭证", _UNRELATED, "本稿未关联实付凭证")

    # Payment and approval notices are formatted from verified structures.
    # The only model field in an approval notice is the translated scope.
    if approval:
        amount = Decimal(approval["amount"])
        if budget and budget != (amount, "USD"):
            raise ValueError("草稿待核对，立项金额与决议金额不一致")
        add("金额", _GROUNDED if approval.get("confirmed") else _REVIEW,
            f"{amount} USD · {approval['ckb_total']} CKB（立项折算）", ["TERMS", "FX", "D"])
        if plan.get("stages"):
            add("立项条件", _REVIEW, "请逐项核对翻译后的交付范围与排除条件", ["TERMS"])
    elif not payment:
        options = situation.get("reply_options") or {}
        if options.get("payout_ckb"):
            payout = execution_funds.calculate({**resolution, **options})
            if payout != options["payout_ckb"]:
                raise ValueError("草稿待核对，批准金额与立项总额及本轮余额计算不一致")
            add("金额", _GROUNDED, f"本轮批准 {payout} CKB", ["G", "D"])
        elif budget:
            add("金额", _GROUNDED, f"纪要记载 {budget[0]} {budget[1]}", ["D"])
        elif resolution.get("budget"):
            add("金额", _REVIEW, "金额或币种不明确，请查看纪要原文", ["D"])
        else:
            add("金额", _UNRELATED, "本轮未列明批准金额")
        clarification = decision_guard.clarification_sources(resolution)
        paragraphs = {p["text"]: p["source_ids"] for p in mapping["paragraphs"]}
        outside = content
        for protected in (fixed, context.get("fixed_funding")):
            if protected:
                outside = outside.replace(protected, "", 1)
        boilerplate = set()
        for value in (plan.get("opening"), plan.get("ending"), plan.get("signature")):
            boilerplate.update(p.strip() for p in _BREAK.split(value or ""))
        for index, part in enumerate(_BREAK.split(outside), 1):
            part = part.strip()
            if not part:
                continue
            ids = [k for k in paragraphs.get(part, []) if k in sources]
            ambiguous_amount |= _check_paragraph(part, choice, budget, sources, ids, clarification)
            if part in boilerplate or context.get("kind") == "report" and (
                    part.startswith("# ") or re.fullmatch(r"## \d+\..+", part)):
                continue
            matched = [k for k in ids if _supported(part, k, sources, choice)]
            add(f"依据段 {index}", _GROUNDED if matched else _REVIEW,
                "与本轮记录原文一致" if matched else
                ("引用不能直接确认此段理由，请对照原文" if ids else "缺少可定位的依据，请逐句核对"),
                matched or ids)
        if choice in ("拒绝", "待定", "待补充说明", "未通过评审") and not any(
                row["label"].startswith("依据段") for row in rows):
            add("理由", _REVIEW, "未定位独立的理由或补件要求，请对照本轮材料")
        if ambiguous_amount:
            add("正文金额", _REVIEW, "金额缺少可核对的同口径依据，请检查原申请与批复的区别")
    context["evidence_review"] = dict(body_digest=_digest(content), rows=rows,
                                      needs_review=any(row["status"] == _REVIEW for row in rows))
