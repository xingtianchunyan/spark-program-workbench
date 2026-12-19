"""High-confidence project decisions in a committee reply, after quote removal."""
from __future__ import annotations

import re
import unicodedata


# Match the object of the decision as well as the verb. Approving a payment,
# completing a review and closing a thread do not change the project's state.
_GREETING = re.compile(r"^(?:(?:hi|hello|dear)(?: @?[\w.-]+){0,2}|(?:@[\w.-]+ )?[您你]好),\s*")
_COMMITTEE = r"(?:the )?(?:spark (?:(?:program|project) )?)?committee"
_ACTOR = rf"(?:{_COMMITTEE}|we) (?:has |have )?"
_PROJECT = r"(?:(?:the|your|this) )?project"
_OFFER = r"(?:(?:the|your|this) )?(?:proposal|application|project)"
# A title can occur between "the" and "proposal" in the official decision.
# Avoid consuming a different object, e.g. "the milestone for this proposal".
_TITLE = (r"(?![^,:;!?]{0,160}\b(?:for|of|in|to|on|under|from|about|milestones?|m\d+|payments?|"
          r"installments?|payout|disbursement|reimbursement|deliverables?|review|phase|budget|"
          r"refund|final acceptance|funding(?= proposal))\b"
          r"[^,;!?]{0,160}(?: proposal|'s application| grant application))[^,;!?]{1,160}")
_NAMED = rf"(?:(?:the|your) {_TITLE} proposal|{_TITLE}'s application)"
_ZH_ACTOR = r"(?:(?:星火计划)?委员会|我们)(?:已(?:经)?)?"
_ZH_PROJECT = r"(?:该|本|此)?项目"
_ZH_OFFER = r"(?:(?:该|本|此|你的|您的)?(?:提案|申请|项目)|《[^》]{1,160}》)"
_FINAL_REVIEW = "the committee has completed its final review"
_NAME = r"\w[\w .+&/-]{0,119}"


def _forms(*patterns: str) -> re.Pattern:
    return re.compile("|".join(f"(?:{pattern})" for pattern in patterns))


_COMPLETION = _forms(
    rf"{_ACTOR}approved {_PROJECT} for completion",
    rf"(?:based on the accepted portion of the work, |therefore, )?{_ACTOR}(?:completed its final review and )?"
    rf"approved (?:{_PROJECT}'s completion|project completion|the completion of {_PROJECT})",
    rf"{_PROJECT} (?:is (?:now )?complete|(?:has been|is) (?:successfully |officially )?completed|has passed final acceptance)",
    rf"congratulations on the (?:successful )?completion of {_PROJECT}",
    rf"{_ZH_ACTOR}(?:完成最终评审,)?(?:同意|批准|确认|决定|准予)(?:按已验收的部分)?(?:{_ZH_PROJECT})?(?:正式)?结项",
    rf"{_ZH_PROJECT}已(?:经)?(?:正式|顺利)?(?:结项|通过最终验收)",
    rf"{_ZH_ACTOR}完成最终评审,(?:恭喜[^,。]{{1,160}}顺利|同意按已验收的部分为[^,。]{{1,160}})结项",
    rf"(?:很高兴地?与[您你]分享,\s*)?{_ZH_ACTOR}通过了?\s*{_NAME}项目的结项评估",
)
# Named short notices in execution_replies.completion_notice require both
# sentences. A standalone congratulation may just be about a milestone.
_NAMED_COMPLETION = _forms(
    r"congratulations on the successful completion of [^,;!?]{1,160}",
    r"we have approved the completion of [^,;!?]{1,160} based on the accepted portion of the work",
)
_PROJECT_CONGRATULATIONS = re.compile(
    rf"congratulations to {_NAME} on the successful completion of the (?:proposal|project)")
_SUBTASK = re.compile(r"\b(?:milestones?|m\d+|phase|review|survey|tests?|report|demo|payment|audit|task|stage|deliverables?)\b"
                      r"|%|里程碑|阶段|报告|测试|拨款|打款|初稿|草稿")
# A legacy Chinese notice pairs the actual last transfer with a congratulation
# naming the whole proposal. Neither part alone is a completion decision.
_FINAL_PAID = re.compile(r"最后一期款项:\s*(?:\d+(?:\.\d+)?%,\s*)?[\d,.]+\s*ckb\s*已拨付完毕")
_PROPOSAL_DONE = re.compile(rf"恭喜[您你]成功完成\s*{_NAME}提案")
_CLOSURE = _forms(
    r'由于(?:这个|该|本)提案停止互动已经超过[一二两三四五六七八九十0-9]+个月,因此委员会决定将它设定为["“]已关闭["”]状态',
    rf"(?:(?:however, )?after careful review and consideration, )?"
    rf"{_ACTOR}(?:decided to (?:terminate|close|discontinue)(?: funding for)?"
    rf"|closed|terminated|approved the closure of) {_PROJECT}",
    rf"{_PROJECT} (?:has been|is) (?:officially )?(?:closed|terminated)",
    rf"after careful evaluation by the committee, we regret to announce that the funding for the {_NAME} "
    r"project has been officially terminated",
    rf"(?:[^,。]{{1,60}}交付未达到约定的验收标准,)?{_ZH_ACTOR}(?:决定|确认)?(?:关停|终止|关闭){_ZH_PROJECT}",
    rf"{_ZH_ACTOR}决定终止对{_ZH_PROJECT}的资助",
    rf"经过委员会的?慎重评估,\s*我们遗憾地宣布,\s*对\s*{_NAME}项目的资助已正式终止",
    rf"{_ZH_PROJECT}已(?:经)?(?:正式)?(?:关停|终止|关闭)",
)
_CLOSURE_DISPUTED = re.compile(
    r"\b(?:project|funding)\b[^.!?\n]{0,36}\b(?:not|never)\b[^.!?\n]{0,18}\b(?:closed|terminated|discontinued)\b"
    r"|\b(?:withdrawn|revoked|retracted) the decision to (?:close|terminate|discontinue)\b"
    r"|(?:撤回|撤销)(?:了)?(?:关停|终止|关闭)"
    r"|(?:项目|资助)(?:并未|尚未|没有|未被|并没有)(?:正式)?(?:关停|终止|关闭)")
_REJECTION = _forms(
    rf"{_ACTOR}(?:rejected|declined|decided to reject|completed its review and, after careful discussion, regrets to reject) "
    rf"(?:{_OFFER}|{_NAMED})(?: at this time)?",
    rf"{_OFFER} (?:is|has been) (?:rejected|declined)",
    rf"{_ZH_ACTOR}(?:决定)?(?:拒绝|否决|不予通过){_ZH_OFFER}",
    rf"{_ZH_OFFER}(?:已被拒绝|未获通过|不予通过)",
)
# Two indirect committee notices. Keep the exact objects and require a
# standalone sentence: "approve the project milestone" is not a rejection.
_DENIAL = _forms(
    r"(?:regrettably, )?we won't be able to approve your application",
    rf"(?:(?:after careful consideration, )?{_COMMITTEE} regrets to inform you that )?"
    r"we were unable to approve the project",
)
# Qualifications and historical context can be on a separate line. These
# exclusions apply only to indirect notices, not explicit decisions.
_DENIAL_CONTEXT = re.compile(
    r"\b(?:if|unless|until|pending|not|never|yet|approved|accepted|previous(?:ly)?|earlier|"
    r"last (?:time|round)|historical|quote[ds]?|example|correction|withdrawn|retracted|"
    r"milestones?|m\d+|phase|payments?|installments?|deliverables?|completion)\b"
    r"|[“”\"‘]|(?:并非|不是)拒绝|此前|上次|里程碑|拨款")
_APPROVAL = _forms(
    rf"(?:(?:we are pleased to inform you|i'm glad to share) that )?"
    rf"(?:{_ACTOR}(?:conditionally )?(?:approved|accepted) (?:{_OFFER}|{_NAMED})"
    rf"|{_OFFER} (?:is|has been) (?:conditionally )?(?:approved|accepted))"
    r"(?:(?: for(?: a grant of)?|, with a funding amount of) \$?[\d,.]+(?: usd)?(?: \([^)]*\))?)?",
    rf"(?:{_ZH_ACTOR}(?:决定)?(?:有条件)?(?:(?:批准|通过|同意){_ZH_OFFER}(?:立项)?|(?:批准|通过|同意|正式)立项)"
    r"|立项(?:评审)?(?:有条件)?通过|(?:有条件)?通过立项)"
    r"(?:,\s*(?:资助金额为\s*[\d,.]+\s*美元(?:\([^)]*\))?|(?:申请人)?可在结项时申请尾款))?",
    rf"{_ZH_OFFER}(?:已(?:经)?)?(?:正式立项|获批|(?:有条件)?通过立项(?:评审)?)",
)
_PENDING = _forms(
    r"(?:status: )?pending",
    rf"{_ACTOR}moved {_OFFER} to pending(?: status)?",
    rf"(?:(?:after review|following a review) by {_COMMITTEE}, )?"
    rf"(?:(?:the status of )?{_OFFER}|{_OFFER}'s status) "
    r"(?:is(?: now| still| currently)?|remains|will remain|(?:has been|still) assigned a status of) pending"
    r"(?: while we review [^?]+|, and (?:we|they) would like you to provide explanations [^?]+)?",
    rf"the review of the {_TITLE} grant application remains pending"
    r"(?:, pending further clarification(?: and revision of the proposal)?)?",
    r"(?:经委员会讨论,\s*)?(?:该|本|此)?提案(?:状态)?(?:目前为|仍为|暂为|为)\s*pending(?:\(待处理\))?",
    rf"(?:{_ZH_OFFER}(?:状态)?(?:仍为|暂为|为|:)?\s*)?待定",
)
_DECISIONS = {"Completion": _COMPLETION, "Closure": _CLOSURE, "Rejection": _REJECTION,
              "In-Progress": _APPROVAL, "Pending": _PENDING}
_DISPUTED = re.compile(
    r"\b(?:project|committee)\b[^.!?\n]{0,40}\b(?:not|never|cannot)\b[^.!?\n]{0,32}"
    r"\b(?:complete[d]?|completion|final acceptance)\b|"
    r"\bcompletion (?:has not been|was not|is not) approved\b|"
    r"结项(?:评估|评审|申请)?(?:并未|尚未|没有|未获|未)(?:通过|批准)|"
    r"\b(?:withdraw|revoke|retract)(?:s|n|d|ed)?\b[^.!?\n]{0,48}\bcompletion\b|"
    r"(?:尚未|未能|还未|未|暂不|没有|并非|撤回|撤销|不同意|不予)[^。！？\n]{0,14}(?:结项|通过最终验收)", re.I)


def completion_disputed(text: str) -> bool:
    return bool(_DISPUTED.search(text))


def event_status(text: str) -> str | None:
    """Return one unambiguous decision. Avoid guessing from fragments or tag names."""
    value = unicodedata.normalize("NFKC", text or "").lower().replace("’", "'").replace("**", "")
    # Grant notices can separate the conversion formula with a semicolon.
    # Keep clause boundaries outside parentheses for conflicting decisions.
    value = re.sub(r"\([^()\n]{0,512}\)", lambda m: m[0].replace(";", ","), value)
    found = set()
    previous = ""
    final_paid = False
    denial = False
    for part in re.split(r"[。!;]+|\.(?=\s|$)|[\r\n]+", value):
        sentence = _GREETING.sub("", " ".join(part.split()))
        if not sentence:
            continue
        for status, forms in _DECISIONS.items():
            if forms.fullmatch(sentence):
                found.add(status)
        if _DENIAL.fullmatch(sentence):
            denial = True
        if previous == _FINAL_REVIEW and (
            _PROJECT_CONGRATULATIONS.fullmatch(sentence)
            or (_NAMED_COMPLETION.fullmatch(sentence) and not _SUBTASK.search(sentence))
        ):
            found.add("Completion")
        if _FINAL_PAID.fullmatch(sentence):
            final_paid = True
        if final_paid and _PROPOSAL_DONE.fullmatch(sentence) and not _SUBTASK.search(sentence):
            found.add("Completion")
        previous = sentence
    if denial and not _DENIAL_CONTEXT.search(value):
        found.add("Rejection")
    if "Completion" in found and completion_disputed(value):
        return None
    if "Closure" in found and _CLOSURE_DISPUTED.search(value):
        return None
    return found.pop() if len(found) == 1 else None
