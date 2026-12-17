"""Separate application decisions from reasons, requests and attributed facts.

The caller chooses the outcome from the reviewed record, never from model text.
Only a complete, equivalent assertion may be discarded. An ambiguous assertion
must not eat a reason, a negation, a condition or a different decision.
"""
import re
import unicodedata

from .committee_writing import public_text

# A clause must refer to an application. "We rejected the assumption" and
# "we cannot move forward with testing" are not verdicts on an application.
_ACTOR = r"(?:we|the (?:spark program )?committee)"
_SUBJECT = r"(?:(?:this|the|your|our) )?(?:revised |updated )?(?:proposal|application|project|funding request)"
_OBJECT = rf"(?:{_SUBJECT}|it|this)"
_REVIEW = rf"(?:(?:after|following|upon) (?:careful )?(?:consideration|discussion|(?:review(?:ing)?|assessment) (?:of )?{_SUBJECT}),? )?"
_START = (rf"(?:unfortunately,? )?{_REVIEW}{_ACTOR} (?:have |has )?(?:(?:reviewed|considered|assessed) {_SUBJECT},? "
          r"and (?:have |has )?)?(?:(?:regret|regrets) to (?:inform you|say) that "
          r"(?:we |the committee )?(?:have |has )?)?")
_ACTION = r"(?:approve|fund|accept|support|proceed with|move (?:forward|ahead) with|go ahead with|take forward)"
_DECIDE = r"(?:(?:decided|chosen|agreed|determined|resolved|voted|opted) (?:that (?:we|it) )?)?"
_NO = rf"(?:not to|to not|cannot|can’t|won’t|will not|would not|(?:are|is) (?:unable|not in a position) to) {_ACTION}"
_TIME = r"(?: (?:at (?:this (?:stage|time|point)|present)|for now|in (?:this|the current) round|as a standalone project|in its current form))?"
_REJECT = re.compile(
    rf"(?:{_START}{_DECIDE}(?:{_NO}|(?:to )?(?:reject(?:ed|s)?|decline[ds]?|turn down|pass on)|"
    rf"(?:are|is) (?:declining|rejecting)|against (?:funding|approving|supporting)|"
    rf"(?:won’t|will not) be moving (?:forward|ahead) with|decline[ds]? to {_ACTION}|(?:will|must) (?:reject|decline)) {_OBJECT}(?: for funding)?|"
    rf"{_SUBJECT} (?:has been|is|was) (?:rejected|declined|turned down)|"
    r"(?:经(?:过)?(?:认真|仔细)?(?:审核|审议|讨论|评审)[,，]?)?(?:经)?(?:我们|委员会)(?:已|已经)?(?:决定)?"
    r"(?:拒绝|不予通过|不予批准|不予资助|不予支持|不再推进|无法支持)(?:本次|该|这份|这个|此|本)?(?:提案|项目|申请))"
    rf"{_TIME}")
_PENDING = re.compile(
    rf"(?:{_SUBJECT} (?:is|remains|will remain|is still|has been placed|has been put) (?:pending|on hold)|"
    rf"{_START}{_DECIDE}(?:to )?(?:keep|place|put|leave|mark) {_OBJECT} (?:as |in )?(?:pending|on hold)|"
    rf"{_START}{_DECIDE}(?:to )?defer (?:our |its |the )?decision on {_OBJECT}|"
    r"(?:本次|该|这份|这个|此|本)?(?:提案|项目|申请)(?:的状态)?(?:目前|暂时|仍然|仍)?(?:为|处于|是)?(?:待定|pending)(?:状态)?)"
    rf"{_TIME}")
_APPROVE = re.compile(rf"{_START}{_DECIDE}(?:to |will )?{_ACTION} {_OBJECT}{_TIME}")
# A second, broader check never transforms the text. In particular an
# unparsed qualifier or different subject goes back for review.
_ASSERTION = re.compile(
    rf"\b{_ACTOR} (?:(?:have|has|are|is|will|would|now|cannot|can’t|won’t|unable|not|to|"
    r"decided|decide|voted|resolved|regret|chosen|must|can|unfortunately|conditionally|currently|pleased|happy|be|against) ){0,9}"
    rf"(?:{_ACTION}|reject(?:ed|s)?|decline[ds]?|turn down|defer|moving forward with|proceeding with|funding) (?:{_SUBJECT}\b|(?:this|it)(?=$|[.,;])|"
    r"(?:the |your |this )?[\w+.-]{1,48} (?:proposal|application)\b)|"
    rf"\b{_SUBJECT} (?:is|remains|has been|was|will be) (?:still |now |conditionally )?"
    r"(?:pending|on hold|approved|accepted|declined|rejected)\b|"
    r"(?:委员会|我们)(?:现已|已经|决定|已|将|暂时|正式|一致)*(?:拒绝|暂缓|批准|不予通过|不予资助|同意立项)(?:该|本|此|这个|这份)?(?:申请|项目|提案)")
_BREAK = re.compile(r"(?<=[.!?])(?:\*\*|__)?(?=[ \t\n])|(?<=[。！？])(?:\*\*|__)?|\n")
_CAUSE = re.compile(r"[,;]?\s+(because of|because|since|as(?! a standalone project)|due to)\s+|[，,]?(因为|原因是|由于)", re.I)
_MARKUP = str.maketrans("", "", "*_\u200b\ufeff")
SECTION = re.compile(r"^[ \t]*\[\[(?:reason|ask|suggestion)\]\][ \t]*", re.I | re.M)
_TAG = re.compile(r"^\s*\[\[decision\]\]\s*", re.I)


def _normal(text):
    text = unicodedata.normalize("NFKC", text).translate(_MARKUP).replace("'", "’").casefold()
    value = " ".join(text.split()).rstrip(".。!！")
    return value.replace("we’ve ", "we have ").replace("we’re ", "we are ").replace("we’ll ", "we will ")


def _sentences(text):
    start = 0
    for boundary in _BREAK.finditer(text):
        yield text[start:boundary.end()]
        start = boundary.end()
    if start < len(text):
        yield text[start:]


def _verdict(key):
    for outcome, rule in (("拒绝", _REJECT), ("待定", _PENDING), ("通过", _APPROVE)):
        if rule.fullmatch(key):
            return outcome
    return None


def _decision_key(text, fixed):
    # Normalize *only* the subject identified in the authoritative template.
    value = _normal(text)
    if named := re.search(r"regrets to reject (the .{1,180} proposal) at this time$", _normal(fixed)):
        value = value.replace(named[1], "the proposal")
    return value


def manual_decision(blocks, outcome, fixed):
    """Only an unqualified standalone equivalent can replace an existing verdict."""
    candidates = [b.strip() for b in blocks if _verdict(_decision_key(b, fixed)) == outcome]
    if len(candidates) != 1:
        raise ValueError("草稿待核对，请单独保留一处本轮立项决定，理由和建议另起一段。")
    return candidates[0]


def clean(text, outcome, *, fixed="", verify=False):
    """Keep the original spans of reasons, including Markdown and identifiers."""
    kept = []
    for sentence in _sentences(text):
        marked = _TAG.match(sentence)
        raw = sentence[marked.end():] if marked else sentence
        reason = _CAUSE.search(raw)
        head = raw[:reason.start()] if reason else raw
        key = _decision_key(head, fixed)
        verdict = _verdict(key)
        if not verdict:
            if marked or _ASSERTION.search(_normal(raw)) or "regrets to reject the " in key:
                raise ValueError("草稿待核对，正文另含立项决定或未能区分决定和理由，请单独保留理由。")
            kept.append(sentence)
            continue
        if verdict != outcome:
            raise ValueError("草稿待核对，正文的立项决定与本轮决议不符。")
        if verify:
            raise ValueError("草稿待核对，正文重复了本轮立项决定，请保留一处。")
        if reason:
            rest = raw[reason.end():].strip()
            if not rest or not _normal(rest):
                raise ValueError("草稿待核对，决定后缺少具体理由。")
            if reason[0].strip(" ,;").lower() in ("due to", "because of"):
                rest = "The concern is " + rest
            elif re.match(r"(?:the|we|this|it|there|your|our|a|an|its|no|you)\s", rest):
                rest = rest[0].upper() + rest[1:]
            for token in ("**", "__"):
                if head.count(token) % 2:
                    rest = token + rest
            kept.append(re.match(r"\s*", sentence)[0] + rest + ("\n" if sentence.endswith("\n") else ""))
    return "".join(kept).strip() if not verify else text


# Chinese characters and Latin letters are both Unicode word characters.
# Limit identifier boundaries to ASCII, and compare a copy only: the original
# minutes, paragraph offsets and the text shown in the evidence panel are stable.
_DAO = re.compile(r"(?<![a-z0-9_])(?:community *(?:fund|grants?) *dao|ckb community fund|community dao)"
                  r"(?![a-z0-9_])|社区(?:基金|资助)(?: *dao)?", re.I)
_REDIRECT = re.compile(r"\b(?:recommends?|suggests?|consider|encourages?|apply|applying|approach|submit|better (?:fit|suited)|"
                       r"more (?:appropriate|suitable)|bring|reach out|explore|seek)\b|建议|(?:可以|请)考虑|可(?:向|尝试)|更适合|转投|转向|推荐|不妨|鼓励", re.I)
_NEGATIVE = re.compile(r"\b(?:never|not|no|cannot|\w+n[’']t|avoid|whether|undecided|tbd)\b|"
                       r"不(?:要|可|应|建议|适合|推荐|宜|鼓励|必|用)|禁止|勿|暂缓|待(?:确认|讨论|决定)|"
                       r"未(?:确认|决定|建议)|是否|要不要|[?？]", re.I)
_REPORTED = re.compile(r"\b(?:the applicant|applicants?|they|their|the team|the proposer)\b|申请人|申请方|对方|提案人|开发者|项目方", re.I)
_ADDRESSEE = re.compile(r"(?:建议|请|推荐|鼓励) *(?:申请人|申请方|对方|提案人|开发者|项目方)|"
                         r"\b(?:recommend|suggest|encourage)s? (?:that )?(?:the )?(?:applicants?|team|proposer|they)\b", re.I)
_REFERRAL_MARKUP = str.maketrans("", "", "*`\u200b\ufeff")
_EXTERNAL_SUBMISSION = re.compile(
    r"(?:(?:we|the committee) (?:suggests?|recommends?|encourages?) (?:that )?(?:you )?|please )?"
    r"(?:submit|submitting) (?:a|the|your) (?:new|updated|revised) (?:proposal|application) to (?:the )?"
    rf"(?:{_DAO.pattern})[.!]?", re.I)


def external_submission(text):
    """A single explicit outside destination cannot reopen the Spark application."""
    return bool(_EXTERNAL_SUBMISSION.fullmatch(_normal(text)))


def _referral_lines(text):
    # Split before normalization so full-width question marks retain their force.
    for sentence in _sentences(text):
        for part in re.split("[;；]", sentence):
            value = unicodedata.normalize("NFKC", part).translate(_REFERRAL_MARKUP)
            line = " ".join(value.split())
            if _DAO.search(line) and _REDIRECT.search(line):
                yield line


def referral_sentences(text):
    return [s.strip() for s in _sentences(text.strip()) if any(_referral_lines(s))]


def check_referral(text, sources):
    """Return the actual supporting IDs. Neither a citation nor a forum post is authority."""
    if not any(_referral_lines(text)):
        return []
    matches = []
    for key, record in sources.items():
        if not re.fullmatch(r"[NCT]\d+", key):
            continue
        public = public_text(record.get("text", ""))
        if "仅供核对" in public:
            continue
        for line in _referral_lines(public):
            # A separate Spark rationale can be negative even when the advice
            # after it is affirmative. Keep attribution and doubts intact.
            reason, _, advice = line.rpartition(",")
            if (re.search("spark", reason, re.I) and not _DAO.search(reason)
                    and not _REPORTED.search(reason) and not re.search(r"是否|待确认|[?？]", reason)
                    and re.match(r" *(?:建议|推荐|鼓励|we (?:suggest|recommend)\b)", advice, re.I)):
                line = advice
            if _REPORTED.search(_ADDRESSEE.sub("", line)):
                continue
            if _NEGATIVE.search(line):
                if key.startswith("N"):
                    raise ValueError("草稿待核对，本轮决议备注对转向社区基金有否定或疑问，请核对原文。")
                continue
            matches.append(key)
    if not matches:
        raise ValueError("草稿待核对，本轮未找到建议转向社区基金的委员会依据，请核对决议或委员意见。")
    return list(dict.fromkeys(matches))
