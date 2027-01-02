"""Applicant corrections. Never extract an amount for an approval or infer one by subtraction."""
import re

from . import request_language, review_impact

_FLOOR = re.compile(r"第\s*([1-9]\d{0,8})\s*楼|(?<![a-zA-Z0-9])#([1-9]\d{0,8})(?!\d)")
_PAY = r"(?:请款|拨款|尾款|申请金额|付款申请|申请(?:拨付|发放|支付))"
_EDIT = r"(?:更正|修正|改为|调整[为至]|变更[为至]|改[成至]|修改[为至]|应为|更新为)"
_CORRECTION = re.compile(
    rf"{_PAY}(?:的?金额|数额)?.{{0,26}}?{_EDIT}|(?:更正|修正|调整|修改|变更|替换|取代).{{0,20}}?{_PAY}"
    rf"|(?:^|楼|[，,：:\s])金额\s*{_EDIT}"
    r"|\b(?:(?:chang|revis|replac)(?:e[ds]?|ing)|correct(?:ed|ion|ing)?|(?:amend|adjust)(?:ed|ing)?)\b[^,:!?\n]{0,42}"
    r"\b(?:requested amount|payment|payout|disbursement|installment)\b"
    r"|\bupdat(?:e[ds]?|ing)\s+(?:(?:my|our|the|this|previous)\s+){0,2}(?:payment request|payout request|requested amount)\b"
    r"|\b(?:requested amount|payment request|payment amount|payout request)\b.{0,24}"
    r"\b(?:changed|corrected|revised|updated|should be|instead of|from)\b", re.I)
_PARTIAL = re.compile(
    r"(?:先(?:行)?(?:发放|拨付|支付|拨款)|暂扣|暂缓发放|扣留).{0,50}(?:部分|剩余|暂扣|保留|尾款|请款)"
    r"|(?:请款|尾款|拨款).{0,48}(?:暂扣|扣留|先发)"
    r"|\b(?:releas\w*|pay\w*|disburs\w*)\b.{0,120}\b(?:held back|hold back|withhold|withheld)\b", re.I)
_EXCLUDE = re.compile(
    r"地址|示例|举例|例如|假设|测试(?:转账|付款|支付)|演示金额|(?:设备|开发|项目)预算|费用|成本|已收[到款]|已支付"
    r"|(?:不|不需要|无需|不再|没有|并未|暂不|不用|不要|并非|未曾|不会).{0,10}(?:更正|调整|变更|修改|改为|请款)"
    r"|不变|保持原|\b(?:address|example|demo|test (?:payment|transfer)|budget|costs?|expenses?|received|previously|never|not|unchanged)\b", re.I)
_UNCERTAIN = re.compile(r"[?？]|能否|可否|如果|是否|或者|暂定|计划|拟将|\b(?:if|or|could|would|might|possibly)\b", re.I)
_FROM = re.compile(r"(?:从|由|原为?|\bfrom\b).{0,32}(?:改为|更正为|调整[为至]|变更[为至]|改[成至]|修改[为至]|\bto\b)|\binstead of\b", re.I)


def pointers(text):
    return sorted({int(a or b) for a, b in _FLOOR.findall(text)})


def identify(text):
    """Match intent in author prose, before truncating the excerpt. Conflicting pointers stay unresolved."""
    prose = re.sub(r"https?://\S+", "", request_language.prose(text))
    matches = []
    for line in re.split(r"[。！!;；\n]|(?<=\.)\s+", prose):
        if not _EXCLUDE.search(line) and _PARTIAL.search(line):
            matches.append(("clarify", line))
            continue
        # A leading correction label belongs to the following clause only.
        sentence = re.sub(r"^(\s*(?:(?:更正|修正)(?:一下)?|correction))\s*[,，:：]\s*", r"\1 ", line, flags=re.I)
        for _, clause in request_language.clauses(sentence):
            if not _CORRECTION.search(clause) or _EXCLUDE.search(clause):
                continue
            amounts = list(review_impact._PRICE.finditer(clause))
            certain = (not _UNCERTAIN.search(line)
                       and (len(amounts) == 1 or len(amounts) == 2 and _FROM.search(clause)))
            matches.append(("replace" if certain else "clarify", line))
    if matches:
        mode, line = matches[0]
        if len(matches) > 1:
            mode, line = "clarify", prose
        return dict(mode=mode, targets=pointers(prose)), request_language.amount_excerpt(" ".join(line.split()), 320)


def successors(targets, items):
    """A second correction may point to the original post, not the preceding correction."""
    current = set()
    for n in targets:
        while new := items.get(n, {}).get("replaced_by", {}).get("payment"):
            if int(new) <= n:
                break
            n = int(new)
        current.add(n)
    return current


def selected(rows, targets):
    return [r for r in rows if int(r["floor"]) in targets or int(r.get("reply_floor") or 0) in targets]


def candidates(event, items, active):
    rows = [r for r in active.values() if r.get("payment_requested")]
    targets = set(event["amendment"]["targets"])
    if event.get("reply_to"):
        targets.add(event["reply_to"])
    if not targets:
        return rows, len(rows) == 1
    targets = successors(targets, items)
    matched = selected(rows, targets)
    # A reply to a committee member may not itself point to a request.
    # Never guess a replacement or allow approval against a possibly stale claim.
    return matched or rows, len(targets) == len(matched) == 1


def snapshot(conn, topic, week):
    from . import execution_signals, review_calendar as cal
    history = cal.get(conn, "execution_history:" + topic)
    if history.get("week") == week and any(e.get("intent_version") == 4 for e in history.get("events", ())):
        return execution_signals.describe(conn, topic, week)
    return cal.get(conn, f"execution_snapshot:{topic}:{week}")


def restrictions(conn, topic, week, execution=None):
    """Use the same holds for votes, counts, history and new approvals. Never change frozen revisions."""
    from . import agenda_rounds, execution_signals, forum_intake, review_calendar as cal
    topic = str(topic)
    if execution is None:
        execution = snapshot(conn, topic, week)
    rows = execution.get("review_items", ())
    held = {}
    for row in rows:
        floor = row["floor"]
        for part, new in row.get("replaced_by", {}).items():
            held[floor, part] = f"请核对第 {new} 楼，原事项仅供查阅"
        if row.get("pending_change"):
            held[floor, "payment"] = f"第 {row['pending_change']} 楼涉及请款变更，待澄清"
        if row.get("change_type") == "clarify":
            held[floor, "payment"] = "请款变更待澄清，不可直接用作拨款申请"

    # A separate full discovery can suspend, but cannot adopt a replacement.
    # A read-only check-topic preview rolls back even this observation.
    info = agenda_rounds.read(conn, topic, week)
    known = info.get("execution_materials")
    if not known or info.get("closed") or cal.closed_for(cal.get(conn, cal.EVENT + week), topic):
        return held
    archive = forum_intake.read(conn, topic)
    latest = archive.get("review", {})
    posts = archive.get("posts", {})
    for n, data in latest.get("impact", {}).items():
        if known.get(n) == latest.get("materials", {}).get(n):
            continue
        if data.get("supplement_for"):
            held[data["supplement_for"], "review"] = f"第 {n} 楼有补充材料，待核对"
        targets = data.get("payment_change")
        if targets is None:
            # Old discovery archives did not save reply pointers. They can
            # suspend a vote, never establish the successor of an application.
            post = posts.get(n, {})
            text = post.get("text")
            if (not text or post.get("restricted") or post.get("username") != posts.get("1", {}).get("username")
                    or execution_signals.request_digest(text) != latest["materials"].get(n)):
                continue
            change = identify(execution_signals._without_examples(text))
            if not change:
                continue
            targets = change[0]["targets"]
        targets = successors(targets, {int(r["floor"]): r for r in rows})
        reason = f"第 {n} 楼涉及请款变更，待核对采用"
        held[n, "payment"] = reason
        possible = [r for r in rows if int(r["floor"]) < int(n)
                      and r.get("matters", {}).get("payment") in ("open", "waiting", "acknowledged")]
        for row in selected(possible, targets) or possible:
            held[row["floor"], "payment"] = reason
    return held


def check_approval(conn, topic, week, floor, approved):
    """An unrelated floor cannot be used to evade a hold. Earlier approvals follow the whole request."""
    from . import review_calendar as cal
    topic = str(topic)
    latest = cal.get(conn, "execution_history:" + topic).get("week")
    for when in dict.fromkeys((week, latest or week)):
        execution = snapshot(conn, topic, when)
        held = restrictions(conn, topic, when, execution)
        if not any(part == "payment" for _, part in held):
            continue
        rows = {r["floor"]: r for r in execution.get("review_items", ())}
        row = rows.get(floor, {})
        if ((floor, "payment") in held or row.get("matters", {}).get("payment") not in ("open", "acknowledged")):
            raise ValueError("请款已变更或待澄清，请核对新申请楼层及金额后再审批")
        current = floor
        while origin := rows.get(current, {}).get("origin_floor"):
            if rows.get(origin, {}).get("replaced_by", {}).get("payment") != current or int(origin) >= int(current):
                break
            if origin in approved:
                raise ValueError("原申请已经批准拨款，请勿按更正楼层重复审批")
            current = origin
