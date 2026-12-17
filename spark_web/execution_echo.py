"""Keep independently confirmed review, grant and closure outcomes out of free prose."""
import re
import unicodedata

from .execution_decisions import COMBINED, FUNDING
from .execution_replies import CLOSURES


# Match a whole decision, never a topic keyword. In particular, payment SDKs,
# test results and statements about the *next* milestone are not dispositions.
_TARGETS = {
    "milestone": r"(?:deliverables for (?:(?:the|this) )?)?(?:milestone(?: \d+)?|m\d+)(?: deliverables)?|里程碑(?: *m?\d+)?",
    "funding": r"(?:(?:final|requested) )?(?:installment|disbursement|payment|funding)(?: request)?|(?:本期)?拨款(?:申请)?",
    "completion": r"(?:project(?:’s)? )?completion|项目结项|结项",
    "application": r"(?:grant )?(?:proposal|application)|提案|立项",
    "project": r"project|项目",
}
_ACTIONS = {
    "approve": r"(?:conditionally )?(?:approved?|accept(?:ed)?|authori[sz]ed?)|passed(?: review)?|批准|通过(?:评审)?|同意",
    "decline": r"declined?|reject(?:ed)?|did not pass(?: review)?|拒绝|未通过(?:评审)?|未批准",
    "defer": r"defer(?:red)?(?: (?:our|its) decision on)?|on hold|pending|暂缓(?:审批)?",
    "complete": r"complete(?:d)?|结项",
    "close": r"closed?|terminated?|discontinued?|关停|终止|关闭",
}
_TARGET = "(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _TARGETS.items()) + ")"
_ACTION = "(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _ACTIONS.items()) + ")"
_SUBJECT = r"(?:(?:the|your|this|an?|our) )?(?:该|本次)?"
_ACTIVE = re.compile(
    r"(?:(?:we|the (?:spark program )?committee)(?:’ve|’s| have| has)? (?:decided to )?|"
    r"(?:我们|委员会)(?:已|已经|决定|已决定)?)"
    + _ACTION + r" *(?:了)?" + _SUBJECT + _TARGET)
_PASSIVE = re.compile(_SUBJECT + _TARGET + r"(?: (?:is |was |has |have |been |now |still |remains ){0,3}|"
                      r" *(?:已|已经|被|现已|已获)?)" + _ACTION)
_DETAIL = re.compile(
    r" *(?:(?:for|of|at) )?(?:[$¥\d%]|usd\b|ckb\b)| (?:because|since|and|but|provided|if|subject to)\b|"
    r"[，,：:]|因为|由于|并且")
_MARKUP = str.maketrans("", "", "*_\u200b\ufeff")
_AMOUNT = re.compile(r"(?:we|the (?:spark program )?committee)(?: have| has|’ve)? "
                     r"(?:approved?|authori[sz]ed?) (?:the |this |an? )?"
                     r"(?:\$|usd |[\d,.]+ *(?:ckb|usd|% +(?:installment|payment|disbursement|grant)))")
_SENTENCE = re.compile(r"(?<=[.!?])(?=\s)|(?<=[.!?]\*\*)(?=\s)|(?<=[。！？\n])")


def _expected(context, resolution):
    if context.get("approval"):
        return {"application": "approve"}
    situation = context.get("draft_situation") or {}
    decision = resolution.get("decision") or situation.get("recorded_decision")
    options = situation.get("reply_options") or resolution
    expected = {}
    if decision in ("通过评审", COMBINED):
        expected["milestone"] = "approve"
    elif decision == "未通过评审" and options.get("reply_matter", "milestone") == "milestone":
        expected["milestone"] = "decline"
    elif decision in ("完成", "通过并结项"):
        expected["completion"] = "approve"
        expected["project"] = "complete"
    elif decision in CLOSURES or decision == "关闭":
        expected[options.get("closure_scope") or ("project" if decision in CLOSURES else "unspecified")] = "close"
    if decision in FUNDING:
        expected["funding"] = "approve"
    elif decision == "通过评审" or (decision == "未通过评审" and not options.get("review_scene")):
        if options.get("funding_action") in ("defer", "decline", "approve"):
            expected["funding"] = options["funding_action"]
    return expected


def _inspect(text, context, resolution, *, remove):
    allowed = _expected(context, resolution)
    options = (context.get("draft_situation") or {}).get("reply_options") or resolution
    kept = []
    sentences = _SENTENCE.split(text)
    for sentence in sentences:
        plain = unicodedata.normalize("NFKC", sentence).lower().replace("'", "’")
        value = " ".join(plain.translate(_MARKUP).split()).rstrip(".。!")
        if _AMOUNT.match(value):
            raise ValueError("草稿待核对，正文重复或更改了拨款决定，请仅保留核验依据。")
        match = _ACTIVE.match(value) or _PASSIVE.match(value)
        if not match:
            kept.append(sentence)
            continue
        tail = value[match.end():]
        if tail and not _DETAIL.match(tail):
            kept.append(sentence)
            continue
        scope = next(k for k in _TARGETS if match[k])
        action = next(k for k in _ACTIONS if match[k])
        number = re.search(r"\d+", match[scope])
        if (tail or allowed.get(scope) != action
                or ("conditionally" in match[action] and scope != "application")
                or (number and "M" + number[0] != options.get("milestone_id"))
                or (scope == "application" and bool(context["approval"].get("conditional"))
                    != ("conditionally" in match[action]))):
            raise ValueError("草稿待核对，正文包含额外或不一致的评审、拨款或关停决定，请核对原始决议。")
        if not remove:
            raise ValueError("草稿待核对，正文重复了已确认的决定，请仅保留具体理由和核验结果。")
    return "".join(kept).strip() if len(kept) != len(sentences) else text


def clean(text, context, resolution):
    """Drop only unqualified matching sentences. Never drop an amount or condition."""
    return _inspect(text, context, resolution, remove=True)


def validate(text, context, resolution):
    """Reject additional decisions in an edited paragraph without modifying it."""
    _inspect(text, context, resolution, remove=False)
