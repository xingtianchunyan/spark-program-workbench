"""Narrow distinctions between quoted UI, discussion, and committee requests."""
import re


_PROMPT = re.compile(
    r"(?:\b(?:screen|dialog|prompt|button|interface|modal|pairing link|app|browser|menu|UI)\b"
    r"[^.?!\n]{0,56}\b(?:says?|shows?|asks?|reads?|displays?|prompts?)\b[^.?!\n]{0,34}"
    r"|(?:弹窗|按钮|对话框|配对链接|界面|屏幕).{0,20}?(?:显示|提示|询问|弹出))"
    r"""[\s:：]*["“‘「『]([^"”’」』\n]{1,108}[?？])["”’」』]""", re.I)
_SELF_ANSWER = re.compile(
    r"\bwho\s+(?!should\b|can\b|will\b|could\b|would\b)[^?!.;\n]{3,105}\?"
    r"(?=[ \t]+(?:those|people|users|developers|participants)\s+(?:who|that)\s+\w+)"
    r"|谁[^？?。！\n]{2,62}[?？](?=\s*(?:是|就是|正是)?那些.{2,40}的(?:人|用户|开发者))", re.I)
_DIRECT = re.compile(r"\b(?:you|your|committee|please|grant|deadline|funding)\b|委员会|请问|你们|贵方|拨款", re.I)
_FIXED = re.compile(r"已(?:经)?(?:修复|解决|修正|改好)|\b(?:fixed|resolved|patched)\b", re.I)
_CHECK = re.compile(r"(?:请|烦请|麻烦)(?:大家|委员(?:会)?|你们|您)?(?:帮忙)?(?:再(?:次)?)?(?:检查|复查|复测|重测|测一?下|验证)"
                    r"|\b(?:please|kindly|could you|can you)\s+(?:re-?test|check again|verify the fix|try again)\b", re.I)
_FUTURE = re.compile(r"未修复|尚未|还没|暂不|无需|不必|不用|之后再|下周再|修复后|如果|计划修复"
                     r"|\b(?:not|once|if|when|after|will be|isn't|hasn't|isn’t|hasn’t)\b", re.I)
_SCHEDULE = re.compile(r"(?:每周|周报|每星期|定期更新)|\b(?:weekly (?:reports?|updates?)|updates? every|every (?:mon|tue|wed|thu|fri|sat|sun))", re.I)
_ACCEPT = re.compile(r"^(?:完全没问题|这个时间可以|按这个时间更新|时间安排没问题|时间可以|这个时间没问题)"
                     r"(?:[，,。！!\s]|$)|^(?:that (?:time |schedule )?works for (?:us|me)|that time is fine)\b", re.I)
_PROMOTION = re.compile(r"推广|宣传|转发|征集.{0,12}反馈|\b(?:promote|publicize|share (?:our|my|this) post)\b", re.I)
_CONDITIONAL = re.compile(r"(?:可以|考虑).{0,12}(?:转发|推广|宣传)|\b(?:may|could|can)\s+(?:consider\s+)?(?:help(?:ing)? (?:to )?)?(?:forward|promote|share)\b", re.I)


# A quoted node-to-node demo command may contain both "Ask" and "payment".
# Only strip that self-contained example, never a following funding request.
_NODE_DEMO = re.compile(
    r'^[ \t]*Ask:[ \t]*["“](?:start|run|launch) (?:a )?Fiber with [0-9]+ nodes?(?: in a line)? and '
    r'\bsend a (?:multi-hop )?payment from node [0-9]+ to node [0-9]+\.?["”][ \t]*$',
    re.I | re.M)


def display_excerpt(text):
    """Drop a separate demo prefix in old summaries without rewriting stored facts."""
    first, separator, rest = text.partition(" · ")
    if separator and rest.strip() and _NODE_DEMO.fullmatch(first):
        return rest.strip()
    return text


def prose(text):
    """Ignore quoted node demos, local UI punctuation and explicit self-answers."""
    def prompt(match):
        if _DIRECT.search(match[1]):
            return match[0]
        return match[0].replace(match[1], match[1][:-1])
    text = re.sub(r"(?<=\[\])\?(?=\s*\|)", "", text)
    text = _NODE_DEMO.sub("", text)
    text = _PROMPT.sub(prompt, text)
    return _SELF_ANSWER.sub(lambda m: m[0] if _DIRECT.search(m[0]) else m[0][:-1], text)


def retest(text):
    for part in re.split(r"[\n。！!;；]|(?<=\.)\s+", re.sub(r"https?://\S+", "", text)):
        if _FIXED.search(part) and _CHECK.search(part) and not _FUTURE.search(part):
            return True
    return bool(re.search(r"(?:已(?:经)?(?:修复|解决|修正)|\b(?:fixed|resolved|patched)\b)[。.!！]\s*"
                          r"(?:请(?:再次)?(?:复测|检查|重测)|please (?:re-?test|check again|try again))", text, re.I)
                and not _FUTURE.search(text))


def subject(text):
    if _SCHEDULE.search(text) and len(re.findall(r"[?？]+", text)) == 1 and re.search(
            r"does (?:that|this) (?:time )?work for you|is (?:that|this) (?:time|schedule) (?:ok|fine)"
            r"|这个时间(?:可以|合适)吗|这样安排可以吗", text, re.I):
        return "schedule"
    if _PROMOTION.search(text) and len(re.findall(r"[?？]+", text)) == 1:
        return "promotion"
    return ""


def answer(text):
    text = re.sub(r"^(?:(?:hi|hello)\s+)?@[\w.-]+[,，]?\s*", "", text.strip(), flags=re.I)
    if _ACCEPT.search(text) and not re.search(r"但是|不过|还需|暂时|待确认|稍后|[?？]|\b(?:but|unless|pending)\b", text, re.I):
        return "schedule"
    if _CONDITIONAL.search(text) and re.search(r"\b(?:if you|otherwise|please specify)\b|如果|请先", text, re.I):
        return "promotion"
    return ""


# A comma followed by exactly three digits inside a number is not a clause break.
# Keep the source punctuation for display and for the original Talk evidence.
_CLAUSE_BREAK = re.compile(
    r"[。！!；;\n]|(?<!\d)[，,]|[，,](?!\d{3}(?!\d))|(?<=\.)\s+|(?<=[?？])(?=[^?？])|"
    r"(?=(?:并(?:且)?|但(?:是)?)(?:暂不|无需|不必|请勿|不用|不要))|"
    r"\s+and\s+(?=(?:I |we )?(?:can|could|will|please|would like|request|provide feedback)\b)", re.I)
_COORDINATED = re.compile(
    r"^(?:并(?:且)?|同时|以及)\s*(?:(?:按(?:照)?|根据|依照)(?:原(?:先|来)?|此前|之前|既定|双方)?"
    r"(?:约定|计划|协议|安排|合同|比例)\s*)?(?:拨付|发放|支付|拨款|打款|放款)(?!的|方式|记录|时间|流程|地址|情况|历史|已)"
    r"|^and\s+(?:(?:also|then)\s+)?(?:release|disburse|pay|transfer|issue)\b", re.I)
_NUMBER = r"(?<![\d.,，])\d+(?:[,，]\d{3})*(?:\.\d+)?"
_UNIT = r"(?:CKB|USD[IT]?|美元|美金|[%％])"
_AMOUNT = re.compile(rf"{_NUMBER}\s*{_UNIT}|(?:[$＄]|CKB|USD[IT]?)\s*{_NUMBER}", re.I)


def clauses(text):
    """Yield the preceding delimiter and clause. Never carry intent across a sentence."""
    start, separator = 0, ""
    for match in _CLAUSE_BREAK.finditer(text):
        yield separator, text[start:match.start()]
        start, separator = match.end(), match[0]
    yield separator, text[start:]


def coordinated_payment(text):
    return bool(_COORDINATED.match(text.lstrip()))


def amount_excerpt(text, limit):
    """Shorten only presentation text. Keep a complete amount with its currency."""
    if len(text) <= limit:
        return text
    # If the amount falls beyond the cutoff, show its immediate context, not a
    # partial number. Never join two parts of the same number across an ellipsis.
    amounts = list(_AMOUNT.finditer(text))
    if not amounts or amounts[-1].end() < limit:
        return text[:limit-1].rstrip() + "…"
    end = amounts[-1].end()
    start = max(0, end - limit + 2)
    for amount in amounts:
        if amount.start() < start < amount.end():
            start = amount.end()
    return "…" + text[start:end].strip() + ("…" if end < len(text) else "")
