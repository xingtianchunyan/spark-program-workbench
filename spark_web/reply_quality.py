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
_REVIEW = r"(?:the |our |its |this )?(?P<stage>final|completion|milestone) (?:review|assessment|evaluation)"
_BARRIER = (r"(?:(?:cannot|can’t)(?: yet)?|(?:are|is) (?:currently |still )?"
            r"(?:(?:not (?:yet )?able|unable) to|not (?:yet )?in a position to))")
_CLARIFY = r"(?:some )?(?:further |more |additional )?(?:clarifications?|details|information|evidence|materials)"
_FINISH = r"(?:complete|finali[sz]e|conclude|finish|proceed with)"
_BEFORE = rf"(?:before (?:{_ACTOR}|it) can {_FINISH}|before (?:completing|finali[sz]ing|concluding))"
_TIME = r"(?:at (?:this stage|this time|this point|present)|for now|currently)"
_HELD = re.compile(
    rf"(?:{_TIME},? )?(?:{_ACTOR} (?:still )?{_BARRIER} {_FINISH} |"
    rf"(?:{_ACTOR} (?:still )?(?:needs?|requires?) {_CLARIFY}|"
    rf"{_CLARIFY} (?:is|are) (?:still )?(?:needed|required)) (?:to {_FINISH}|{_BEFORE}) )"
    rf"{_REVIEW}(?: (?:{_TIME}|yet))?", re.I)
_INVERTED = re.compile(
    rf"{_BEFORE} {_REVIEW},? {_ACTOR} (?:still )?(?:needs?|requires?) {_CLARIFY}", re.I)
_STATUS = re.compile(
    rf"{_REVIEW} (?:(?:is (?:still )?|remains )pending (?:further )?clarification|"
    r"is (?:still )?(?:pending|underway|in progress|on hold|incomplete)|"
    r"remains (?:pending|on hold)|(?:cannot|can’t) (?:yet )?be (?:completed|finalized)|"
    r"has not (?:yet )?been (?:completed|finalized))(?: at this (?:stage|time|point))?", re.I)
_ZH = re.compile(
    r"(?:(?:经(?:过)?|在)?(?:我们|委员会)?(?:已(?:经)?)?(?:查看|审阅|评估|了解)(?:了)?"
    r"(?:项目(?:的)?(?:当前|目前)?(?:情况|现状|进展)|本次提交的材料)(?:后)?[，,]?)?"
    r"(?:目前|现阶段|当前)?(?:我们|委员会)?(?:目前|现阶段|当前)?"
    r"(?:(?:(?:暂时|尚|仍|还)?(?:无法|不能|未能|未)完成|"
    r"(?:还|仍|仍然)?需(?:要)?(?:一些)?(?:进一步(?:的)?(?:说明|澄清)|补充(?:说明|材料|信息|证据))[，,]?才能完成)"
    r"(?:本次|该项目的)?(?P<stage>结项|最终|里程碑)(?:评审|审核|审查|验收)|"
    r"(?P<subject>结项|最终|里程碑)(?:评审|审核|审查|验收)(?:尚未完成|暂缓|仍在进行中))")
_REASON = re.compile(r"[,，]?(?: +because +(?!of )| +(?:as|since) +(?=we |the |you |it )|原因是|因为|由于)", re.I)
_BOUNDARY = re.compile(r"(?<=[.!?])(?=\s)|(?<=[。！？])|(?<=\n)")


def _review_matter(situation):
    request = situation.get("request", {}).get("ids", [])
    if (situation.get("conclusion", {}).get("id") == "deferred" and request
            and request[0] in ("completion", "milestone")):
        return request[0]
    return ""


def _introduction(project):
    # A generic review preamble may share its subject with the verdict. No
    # named material or other project's submission may be lost here.
    name = rf"(?: for {re.escape(project)})?" if project else ""
    subject = (rf"(?:(?:the|your) (?:latest |final )?submission{name}|"
               r"the (?:current |present )?(?:state|status|progress) of (?:the|your|this) project|"
               r"(?:the|your) project(?:’s (?:current )?(?:state|status|progress))?)")
    return re.compile(
        rf"^(?:(?:after|upon) (?:reviewing|assessing|evaluating) {subject},? |"
        rf"(?P<actor>{_ACTOR})(?: has| have|’ve|’s)? (?:reviewed|assessed|evaluated) {subject},? "
        r"(?:and|but) (?:(?:concluded|determined|found) that )?)", re.I)


def _normalize(head, intro):
    value = " ".join(head.strip().strip("*").rstrip(".。").strip("*").split()).replace("'", "’")
    match = intro.match(value)
    if match:
        value = value[match.end():]
        if match["actor"] and re.match(r"(?:still )?(?:needs?|requires?|cannot|can’t|is|are)\b", value, re.I):
            value = match["actor"] + " " + value
    return value


def _same_decision(value, matter):
    match = (_HELD.fullmatch(value) or _INVERTED.fullmatch(value)
             or _STATUS.fullmatch(value) or _ZH.fullmatch(value))
    return bool(match and (match[match.lastgroup].lower() in ("milestone", "里程碑")) == (matter == "milestone"))


def without_echo(text, situation, project=""):
    """Keep the substance following a decision and its original citations."""
    matter = _review_matter(situation)
    if not matter:
        return text
    introduction = _introduction(project)
    kept = []
    sentences = _BOUNDARY.split(text)
    for sentence in sentences:
        reason = _REASON.search(sentence)
        head = sentence[:reason.start()] if reason else sentence
        if not _same_decision(_normalize(head, introduction), matter):
            kept.append(sentence)
            continue
        if reason:
            # Keep the original Markdown, identifier case and punctuation in the reason.
            rest = sentence[reason.end():]
            if re.match(r"(?:the|we|some|there|your|our|this|it|a|an|minting) ", rest):
                rest = rest[0].upper() + rest[1:]
            whitespace = re.match(r"\s*", sentence)[0]
            bold = "**" if head.count("**") % 2 else ""
            kept.append(whitespace + bold + rest)
    return "".join(kept).strip() if kept != sentences else text


# Second line of defence for differently phrased summaries. Recognize a
# pending status and a review of the right scope in either order, but only
# when the rest is generic process language. This test never deletes prose.
_SCOPE = re.compile(rf"\b{_REVIEW}\b", re.I)
_HELD_HINT = re.compile(
    r"\b(?:pending|deferred|on hold|cannot|can’t|unable|"
    r"(?:await(?:s|ing)?|waiting for|needs?|requires?) (?:some |a few |further |more |additional )*"
    r"(?:clarifications?|details|information|evidence)|clarifications? (?:is|are) (?:needed|required))\b", re.I)
_PROCESS_WORDS = frozenset((
    "the our its we it this committee spark program before after upon at stage time point currently still "
    "now for from to can cannot can’t be been are is will would have has had yet unable able ready "
    "proceed move moving forward with complete completed completing finalize finalizing finalized finalise "
    "finalised finalising conclude concluding finish finishing reach decision conclusion on hold status "
    "pending remains deferred await awaits awaiting waiting need needs needed require requires required "
    "some a few further more additional clarifications clarification information evidence details"
).split())
_PENDING_ZH = re.compile(
    r"(?:(?:目前|当前|现阶段)[，,]?)?(?:我们|委员会)?(?:在)?(?:完成)?"
    r"(?P<stage>结项|最终|里程碑)(?:评审|审核|审查|验收)(?:之前|前)?[，,]?"
    r"(?:我们|委员会)?(?:目前|仍|仍然|还|尚)?(?:处于等待|有待|等待|需要|需)(?:你方|你|您)?"
    r"(?:进一步|补充|更多)?(?:的)?(?:说明|澄清|信息|材料)(?:中)?")


def has_review_echo(text, situation, project=""):
    """Check generated paragraphs only, *before* adding the fixed decision."""
    matter = _review_matter(situation)
    if not matter:
        return False
    intro = _introduction(project)
    milestone = matter == "milestone"
    for sentence in _BOUNDARY.split(text):
        value = _normalize(sentence, intro)
        if _same_decision(value, matter):
            return True
        if match := _PENDING_ZH.fullmatch(value):
            if (match["stage"] == "里程碑") == milestone:
                return True
        scope = _SCOPE.search(value)
        if not scope or (scope["stage"].lower() == "milestone") != milestone:
            continue
        rest = (value[:scope.start()] + " " + value[scope.end():]).lower().replace(",", " ")
        # Keep other negations out, e.g. "the final review is not pending".
        rest = re.sub(r"\bnot yet (?:able|ready|completed?)\b", "unable", rest)
        if _HELD_HINT.search(rest) and set(rest.split()) <= _PROCESS_WORDS:
            return True
    return False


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
