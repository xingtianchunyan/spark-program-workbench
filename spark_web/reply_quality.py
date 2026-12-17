"""Conservative, local checks for the liaison's generated public prose.

Only drop wording equivalent to a decision already rendered by the workbench.
A possible change of meaning needs a human, never a silently rewritten condition.
"""
import re
import unicodedata

from .committee_writing import public_text


def applies(context, writing):
    role = ((context.get("signer") or {}).get("account") or (writing or {}).get("role")
            or context.get("style_character"))
    return (context.get("kind") == "reply" and role == "xingtianchunyan"
            and not (context.get("materials") or {}).get("payment"))


# Match the *whole* decision clause. Never wildcard over evidence, a milestone
# number, a deadline or a reason. The exact system sentence is handled separately.
_ACTOR = r"(?:we|the (?:spark program )?committee)"
_REVIEW = r"(?:the |our |its |this )?(?P<stage>final|completion|milestone) review"
_BARRIER = (r"(?:(?:cannot|can’t)(?: yet)?|(?:are|is) (?:currently |still )?"
            r"(?:(?:not (?:yet )?able|unable) to|not (?:yet )?in a position to))")
_CLARIFY = r"(?:some )?(?:further |more |additional )?(?:clarification|details|information|evidence|materials)"
_HELD = re.compile(
    rf"(?:(?:at (?:this stage|this time|this point|present)|for now),? )?"
    rf"(?:{_ACTOR} {_BARRIER} (?:complete|finalize|conclude|finish|proceed with) |"
    rf"{_ACTOR} (?:still )?(?:needs?|requires?) {_CLARIFY} "
    rf"(?:to (?:complete|finalize)|before (?:we|it) can (?:complete|finalize)|before completing) )"
    rf"{_REVIEW}(?: (?:at this (?:time|stage|point)|yet|for now))?", re.I)
_STATUS = re.compile(
    rf"{_REVIEW} (?:is (?:still )?(?:pending|underway|in progress|on hold|incomplete)|"
    r"remains (?:pending|on hold)|(?:cannot|can’t) (?:yet )?be (?:completed|finalized)|"
    r"has not (?:yet )?been (?:completed|finalized))(?: at this (?:stage|time|point))?", re.I)
_ZH = re.compile(
    r"(?:目前|现阶段|当前)?(?:我们|委员会)?(?:目前|现阶段|当前)?"
    r"(?:(?:(?:暂时|尚|仍|还)?(?:无法|不能|未能|未)完成|"
    r"(?:还|仍)?需(?:要)?(?:进一步说明|补充(?:说明|材料|信息|证据))才能完成)"
    r"(?:本次|该项目的)?(?P<stage>结项|最终|里程碑)(?:评审|审核|审查|验收)|"
    r"(?P<subject>结项|最终|里程碑)(?:评审|审核|审查|验收)(?:尚未完成|暂缓|仍在进行中))")
_REASON = re.compile(r"[,，]?(?: +because +(?!of )| +(?:as|since) +(?=we |the |you |it )|原因是|因为|由于)", re.I)
_BOUNDARY = re.compile(r"(?<=[.!?])(?=\s)|(?<=[。！？])|(?<=\n)")


def without_echo(text, situation, project=""):
    """Keep the substance following a decision and its original citations."""
    request = situation.get("request", {}).get("ids", [])
    if situation.get("conclusion", {}).get("id") != "deferred" or not request:
        return text
    matter = request[0]
    if matter not in ("completion", "milestone"):
        return text
    # The introductory sentence sometimes includes the project name. Only
    # discard it when it names the current project, not another submission.
    name = rf"(?: for {re.escape(project)})?" if project else ""
    introduction = re.compile(
        rf"^{_ACTOR} (?:(?:has|have) )?reviewed (?:the|your) (?:final )?submission{name} "
        r"and (?:concluded|determined) that ", re.I)
    kept = []
    sentences = _BOUNDARY.split(text)
    for sentence in sentences:
        reason = _REASON.search(sentence)
        head = sentence[:reason.start()] if reason else sentence
        raw = head.strip().strip("*").rstrip(".。").strip("*")
        normalized = " ".join(raw.split()).replace("'", "’")
        normalized = introduction.sub("", normalized)
        match = _HELD.fullmatch(normalized) or _STATUS.fullmatch(normalized) or _ZH.fullmatch(normalized)
        if not match:
            kept.append(sentence)
            continue
        stage = match[match.lastgroup]
        milestone = stage.lower() in ("milestone", "里程碑")
        if milestone != (matter == "milestone"):
            kept.append(sentence)
        elif reason:
            # Keep the original Markdown, identifier case and punctuation in the reason.
            rest = sentence[reason.end():]
            if re.match(r"(?:the|we|some|there|your|our|this|it|a|an|minting) ", rest):
                rest = rest[0].upper() + rest[1:]
            whitespace = re.match(r"\s*", sentence)[0]
            bold = "**" if head.count("**") % 2 else ""
            kept.append(whitespace + bold + rest)
    return "".join(kept).strip() if kept != sentences else text


# Anchor a possible escalation to the same topic in the source and the prose.
# Multiple items often refer to a single N1, so a citation alone isn't proof.
_TOPICS = {
    "推广": r"宣传|推广|\b(?:promot(?:e|ing|ion|ional)|publicity|marketing)\b",
    "界面体验": r"界面|交互设计|用户体验|\b(?:ui|ux|user experience|interface)\b",
    "铸造": r"铸造|铸币|\bmint(?:ing)?\b",
    "钱包": r"钱包|\b(?:wallet|joyid)\b",
}
_MANDATORY = re.compile(
    r"\b(?:must|mandatory|prerequisite|required|condition (?:of|for)|"
    r"cannot (?:approve|finalize|close|complete|accept).{0,48} until|"
    r"before (?:we|the committee) can (?:accept|approve|complete|finalize|close))\b"
    r"|必须|务必|硬性要求|(?:结项|验收)(?:的)?(?:必要)?(?:条件|前提)|否则(?:无法|不能)|才能(?:结项|验收)", re.I)
_NEGATION = re.compile(
    r"\b(?:not (?:a |an )?(?:requirement|required|mandatory|condition|prerequisite)|"
    r"do not (?:need|have) to|optional)\b|无需|不必|并非|不(?:是|作为|属于|要求)", re.I)
_ACCEPTANCE = re.compile(
    r"结项|验收|\b(?:acceptance|final review|completion|complete the project|"
    r"close (?:this|the) project|approve completion)\b", re.I)
_OBLIGATION = re.compile(
    r"\b(?:you|the (?:applicant|team)) (?:must|(?:are|is) required to)|\b(?:mandatory|prerequisite)\b|"
    r"必须|务必|硬性要求", re.I)
_COLLECTIVE = re.compile(
    r"\b(?:address|resolve|fix|complete) (?:all (?:of )?)?(?:the above|these|those|all) "
    r"(?:points|issues|items|concerns|suggestions)\b|"
    r"\b(?:refinements|improvements|changes) are required before (?:a conclusion|we|the committee)\b|"
    r"(?:解决|完成|落实|处理)(?:上述|以上|这些|全部)(?:所有)?(?:问题|事项|建议|要求)", re.I)
_STIFF = re.compile(
    r"\b(?:not (?:yet )?(?:suitable|appropriate|in a position) for (?:us|the committee) to|"
    r"the following (?:points|issues) were noted|"
    r"the applicant (?:should|needs to|must)|hereby inform you)\b|请申请人|建议申请人|申请人应", re.I)
_PRIVATE = re.compile(r"\[\[\s*/?\s*(?:basis|review|decision|decision_only|thanks|closing|minutes)\b", re.I)
_SLOT = re.compile(r"\[[^\[\]\n]{1,80}\](?!\()")
_MARKUP = str.maketrans("", "", "*_\u200b\ufeff")
_CLAUSE_BREAK = re.compile(
    r"(?<=[.!?])\s+|[。！？；;\n]|,\s*(?:but |但)|"
    r",\s*(?=(?:and )?(?:we (?:suggest|recommend|can)|you (?:can|could|may)|建议|可以考虑|委员会可以))", re.I)


def _conditions(sentence, items, ids, warn):
    if _NEGATION.search(sentence):
        return
    if _COLLECTIVE.search(sentence) and any(
            i["kind"] in ("suggestion", "assistance", "arrangement", "unclear") for i in items):
        warn("请区分需要申请人补充的事项、可选建议和委员会安排，避免笼统要求申请人处理全部问题。")
    if not _MANDATORY.search(sentence):
        return
    anchored = [i for i in items if i["source"] in ids]
    for name, pattern in _TOPICS.items():
        if not re.search(pattern, sentence, re.I):
            continue
        relevant = [i for i in items if re.search(pattern, i["text"], re.I)]
        if (relevant and not any(i["kind"] == "requirement" for i in relevant)
                and (_OBLIGATION.search(sentence) or _ACCEPTANCE.search(sentence))):
            raise ValueError(f"草稿待核对，正文将「{name}」写成了未经确认的强制要求，请核对原始决议。")
    if _ACCEPTANCE.search(sentence):
        if items and not any(i["kind"] == "requirement" for i in items):
            raise ValueError("草稿待核对，正文新增了纪要中未确认的验收条件，请核对原始决议。")
        if not any(i.get("condition") for i in anchored):
            warn("请核对正文中的验收条件是否有明确的决议依据。")
    elif _OBLIGATION.search(sentence) and anchored and not any(i["kind"] == "requirement" for i in anchored):
        warn("请核对正文是否把建议或待确认事项写成了强制要求。")


def inspect(parts, context, sources, writing):
    """Report wording and evidence gaps separately from the immutable decision."""
    items = (context.get("reply_brief") or {}).get("items", [])
    warnings = writing.setdefault("warnings", []) if writing else context.setdefault("quality_warnings", [])
    guide = (context.get("liaison_style") or {}).get("guide", "")
    slots = set(_SLOT.findall(guide))

    def warn(message):
        if message not in warnings:
            warnings.append(message)

    for text, ids in parts:
        normalized = unicodedata.normalize("NFKC", text)
        plain = normalized.translate(_MARKUP)
        if _PRIVATE.search(normalized) or public_text(plain) != plain.strip():
            raise ValueError("草稿待核对，正文包含内部标记或未公开内容。")
        if slots.intersection(_SLOT.findall(text)):
            raise ValueError("草稿待核对，正文仍含历史措辞示例中的占位符。")
        if _STIFF.search(plain):
            warn("正文中有会议记录式的表达，请改为直接回应申请人的措辞。")
        substantive = len(plain.strip()) >= 24 or len(re.findall(r"[\u4e00-\u9fff]", plain)) >= 8
        if sources and not ids and substantive and not plain.lstrip().startswith("#"):
            warn("部分正文没有标注有效依据，请核对事实及对申请人的要求。")
        for sentence in _CLAUSE_BREAK.split(plain):
            _conditions(sentence, items, ids, warn)
    cited = {key for _, ids in parts for key in ids}
    missing = sorted({i["source"] for i in items if i["kind"] == "requirement"} - cited)
    if missing and cited:
        warn("正文未引用 " + "、".join(missing) + "，请核对是否遗漏已确认的请求。")
