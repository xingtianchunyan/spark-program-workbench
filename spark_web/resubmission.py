"""Authorize reopening from the decision only, and protect reasons in rejection drafts."""
import re
import unicodedata

from . import proposal_prose
from .committee_writing import public_text


_ZH = r"(?:重提|重投|(?:重新|再次|再|二次|另行)(?:申请|提交|递交|申报))(?:本项目|提案|申请)?"
_EN = r"(?:(?:re-?submit|re-?apply)(?: (?:this|the|your) (?:proposal|application))?|apply again|submit again)"
_MENTION = re.compile(
    rf"{_ZH}|重新评审|再次审核|下一版提案|重开本案|"
    r"\b(?:re-?submit\w*|re-?appl(?:y|ication)\w*|re-?submission\w*|apply again|submit again)\b|"
    r"\b(?:updated|revised|next|new) (?:version of (?:your |the )?)?(?:proposal|application)\b|"
    r"\b(?:review (?:it|this|your proposal) again|reopen (?:this|the) application)\b", re.I)

# Legacy notes had no policy field. Only an entire, affirmative statement counts.
# In particular, never take the positive substring of a question, condition or quote.
_PERMISSION = re.compile(
    rf"(?:(?:本轮|本次)?拒绝,\s*)?(?:委员会(?:决定|同意)?|我们)?"
    rf"(?:(?:欢迎|允许|邀请|鼓励|建议|同意)(?:申请人|申请方|你们?)?|(?:申请人|申请方|你们?)?可(?:以)?){_ZH}|"
    rf"(?:(?:you|the applicant) (?:may|can|are welcome to|is welcome to)|"
    rf"(?:we|the committee) (?:invite|encourage|allow|welcome)s? (?:you|the applicant) to) {_EN}", re.I)
_QUALIFIED = re.compile(
    r"[“”‘’「」『』\"？?]|(?:^|\s)>|前提是|有待确认|尚未决定|未经同意|仅供内部|不对外公开|"
    r"\b(?:subject to|provided that|pending confirmation|internal only)\b", re.I)


def _normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


CONFLICT_WARNING = "公开说明涉及否定、冲突或不明确的重提表述，请人工核对"


def authorization(resolution):
    """Return (may invite, public audit reason). Never include the note in the reason."""
    policy = resolution.get("resubmission")
    if resolution.get("decision") not in (None, "拒绝"):
        return False, "非拒绝决议"
    if policy == "deny":
        return False, "纪要明确不允许重提"
    if "resubmission" in resolution and policy != "allow":
        return False, "纪要未明确授权重提"
    note = _normalize(public_text(str(resolution.get("note") or "")))
    statements = [part.strip() for part in re.split(r"[。!;]|\.(?=\s|$)", note) if _MENTION.search(part)]
    # A quoted passage or a proviso can span several sentences.
    if statements and (_QUALIFIED.search(note) or any(not _PERMISSION.fullmatch(part) for part in statements)):
        return False, CONFLICT_WARNING
    if policy == "allow":
        return True, "纪要明确允许重提"
    if statements:
        return True, "旧版纪要公开说明明确允许重提"
    return False, "旧版纪要无明确重提授权"


_INVITE = re.compile(
    r"\b(?:please|we (?:would |will |are happy to )?(?:invite|welcome|encourage|look forward|review)|"
    r"you (?:may|can|could|should|wish|want|are (?:welcome|invited))|should you|"
    r"(?:suggest|recommend|invite|encourage|welcome|allow)s?|feel free|consider|"
    r"resubmission is (?:welcome|allowed))\b|^(?:re-?submit|re-?apply)\b|"
    r"欢迎|(?<!申)请|可(?:以)?(?:重|再)|可以|期待|鼓励|建议|允许|邀请|不妨", re.I)
_UNCLEAR = re.compile(r"if you (?:wish|want)|should you wish|please (?:provide|revise|submit)|"
                      r"reconsider|revisit|复审|补件|继续推进", re.I)
_STANDALONE = re.compile(
    rf"(?:{_PERMISSION.pattern})|(?:请|不妨){_ZH}|(?:please |feel free to |you could )?{_EN}|"
    r"(?:(?:we|the committee) (?:suggests?|recommends?|encourages?) (?:that )?you |please |you may )"
    r"submit (?:a|the|your) (?:new|revised|updated) (?:proposal|application)(?: to (?:the )?spark(?: program)?)?|"
    r"(?:(?:should you wish|if you wish) to proceed, )?please provide (?:a demo(?:nstration)?|"
    r"more information|additional details) before (?:resubmitting|reapplying)", re.I)
_NEGATIVE = re.compile(
    r"(?:我们|委员会)?(?:不|暂不|不再)(?:欢迎|建议|鼓励|允许|邀请|接受)(?:申请人|你们?)?"
    rf"{_ZH}|(?:we (?:do not|don[’']t) (?:recommend|encourage|invite) (?:you to )?|you (?:may not|cannot) )"
    rf"(?:{_EN}|resubmitting|reapplying)", re.I)
_JOIN = re.compile(r"[,，;；]\s*(?:(?:and|but|so|however)\s+|但(?:是)?|因此|所以)?|\s+(?:and|but|so)\s+", re.I)
_DEPENDENT = re.compile(r"(?:^|[,;]\s*)(?:but )?(?:if|once|when|unless|because|since|although|after|before|should you)\b|"
                        r"(?:^|[，,；;]\s*)但?(?:如果|假如|若|一旦|只有|只要|除非|待|因为|由于|虽然)|"
                        r"(?:之后|以后|时|后)$", re.I)
_CITATIONS = re.compile(r"(?:\s*\[\[\s*(?:/\s*)?basis(?:\s*[:：][^\[\]\r\n]*)?\s*\]\])+$", re.I)
_LABEL = re.compile(r"^\s*\[\[(?:thanks|closing|reason|ask|suggestion)\]\]\s*", re.I)
_UNSAFE = "重提邀请与其他内容无法安全分开，请人工核对拒绝理由及后续建议"


def _check_sentence(sentence, writing):
    marker = _CITATIONS.search(sentence)
    body = sentence[:marker.start()] if marker else sentence
    text = _normalize(_LABEL.sub("", body).strip().rstrip(".!。！").replace("**", ""))
    if _MENTION.search(text):
        if proposal_prose.external_submission(text):
            # A referral to another program still needs the usual source check.
            return sentence
        if _STANDALONE.fullmatch(text):
            return sentence[marker.start():] if marker else ""
        # Remove only a self-contained invitation adjacent to an independent reason.
        # Keep the original wording and paragraph references for the reason.
        boundaries = list(_JOIN.finditer(body))
        if boundaries:
            first = boundaries[0]
            if first[0][0] in ";；" and _STANDALONE.fullmatch(_normalize(body[:first.start()])):
                # Only a semicolon unambiguously terminates a leading invitation.
                remainder = sentence[first.start()+1:].lstrip()
                if _MENTION.search(remainder) or _UNCLEAR.search(remainder):
                    raise ValueError(_UNSAFE)
                return remainder
            boundary = boundaries[-1]
            tail = _normalize(body[boundary.end():].strip().rstrip(".!。！"))
            if _STANDALONE.fullmatch(tail):
                head = body[:boundary.start()].rstrip()
                reason = _LABEL.sub("", head).strip()
                if (not reason or _MENTION.search(reason) or _DEPENDENT.search(reason)
                        or _QUALIFIED.search(reason) or _UNCLEAR.search(reason)):
                    raise ValueError(_UNSAFE)
                end = "。" if boundary[0][0] in "，；" else "."
                return head + end + sentence[len(body):]
        if _INVITE.search(text) and not _NEGATIVE.fullmatch(text):
            raise ValueError(_UNSAFE)
    elif not _UNCLEAR.search(text):
        return sentence
    if writing is not None:
        warning = "请核对后续建议是否暗示重开本案"
        if warning not in writing["warnings"]:
            writing["warnings"].append(warning)
    return sentence


def check_sentences(block, writing):
    """Filter a paragraph only when the caller has disallowed invitations."""
    sentences = re.split(r"(?<=[.!?])(?=\s)|(?<=[。！？])|(?=\n\[\[basis:)", block)
    return "".join(_check_sentence(part, writing) for part in sentences).strip()
