"""Check payment language while a decision is deferred. Never change the saved prose."""
from decimal import Decimal
import re
import unicodedata

# The same amount can be a request, a grant or a receipt. A match in a public
# note establishes only the amount of an inquiry, never approval or execution.
_MONEY = re.compile(r"(?:(US\$|USD[ITC]?|CKB|\$)\s*)?([+-]?\d+(?:,\d{3})*(?:\.\d+)?)"
                    r"\s*(美元|美金|USDT|USDI|USDC|USD|CKB|\$|%|percent\b)?", re.I)
_UNITS = {"美元": "USD", "美金": "USD", "$": "USD", "US$": "USD", "PERCENT": "%"}


def _value(match):
    prefix, number, unit = match.groups()
    units = {_UNITS.get(token.upper(), token.upper()) for token in (prefix, unit) if token}
    if len(units) != 1:
        raise ValueError("草稿待核对，金额币种或比例互相矛盾")
    return Decimal(number.replace(",", "")), units.pop()


def amounts(text):
    for match in _MONEY.finditer(text):
        if match[1] or match[3]:
            yield match, _value(match)


def _scaled_or_incomplete(match):
    tail = match.string[match.end(3 if match[3] else 2):]
    return re.match(r"[a-z0-9万亿]|[.,]\d|\s*(?:[kmb]|million|billion|thousand)\b", tail, re.I)


def _public_values(text):
    for match in _MONEY.finditer(text):
        if (match[1] or match[3]) and not _scaled_or_incomplete(match):
            try:
                yield _value(match)
            except ValueError:
                continue  # Conflicting units cannot authorize a figure.


_SENTENCE = re.compile(r'(?<=[。！？；;])(?!["”」])|(?<=[!?])\s+|(?<!\d\.)(?<=\.)\s+|\n+')
# Do not turn a denial into an assertion. Only mask the denied predicate;
# a second assertion in the same sentence must still pass all checks.
_NEGATIVE = re.compile(
    r"\b(?:not|cannot|[a-z]+n['’]t) (?:yet |been |already |so far )*"
    r"(?:approv(?:e|ed)|authori[sz](?:e|ed)|pa(?:y|id)|reimburs(?:e|ed)|disburs(?:e|ed)|releas(?:e|ed)|sen[dt]|transfer(?:red)?)\b"
    r"|\bno (?:\w+ ){0,3}(?:payment|funds?|funding|disbursement|balance) "
    r"(?:has |have |been |was |is |yet )+(?:approved|authori[sz]ed|paid|released|sent|transferred)\b"
    r"|(?:尚未|还未|没有|并未|暂未|暂时无法|尚无法|暂时?不(?:予|会)?|未)(?:被|获|获得|正式|予以)*(?:获批|批准|同意|支付|打款|拨付|发放|转账|报销)")
_QUOTE = re.compile(
    r"(?:\b(?:you|the applicant|your report) (?:said|wrote|reported|stated|claimed|states?|says?)"
    r"|(?:你|您|申请人|报告)(?:在.{0,12}中)?(?:提到|写道|称|表示))\s*[:,]?\s*[\"“「]([^\"”」\n]+)[\"”」]")
_OBJECT = re.compile(r"\b(?:payments?|payouts?|funds?|funding|disbursements?|instal{1,2}ments?|"
                     r"tranches?|balance|grant|reimbursement|transfer|(?:requested|remaining|outstanding|additional) amount)\b"
                     r"|拨款|发放|款项|资金|尾款|付款|经费|资助|报销|追加款|补助|余款")
_APPROVAL = re.compile(
    r"\b(?:we|committee) (?:have |has |will |shall |can |now |[a-z]+ly |already |decided to |agreed to ){0,5}"
    r"(?:approv(?:e[ds]?)|authori[sz]e[ds]?|accept(?:s|ed)?)\b"
    r"|\b(?:is|are|has|have|was|were|will|been|now|already) (?:been |be |now |already |[a-z]+ly ){0,4}(?:approved|authori[sz]ed|accepted)\b"
    r"|^(?:\d+[.)、] *)?(?:approved|authori[sz]ed)\b|\bapproval (?:has been |was |is )?granted\b"
    r"|(?:批准|核准|同意|获批|审批通过)")
_TRANSFER = re.compile(
    r"\b(?:we|committee) (?:have |has |will |shall |now |already |just |[a-z]+ly |agreed to |decided to ){0,5}"
    r"(?:pa(?:y|id)|sen[dt]|disburs(?:e|ed)|"
    r"releas(?:e|ed)|transfer(?:red)?|wir(?:e|ed)|issu(?:e|ed))\b"
    r"|\b(?:will|shall) (?:be |soon )*(?:receive|get|release|send|pay|disburse)\b"
    r"|\b(?:is|are|was|were|been|be) (?:[a-z]+ ){0,3}(?:paid|released|sent|issued|disbursed|transferred|wired)\b"
    r"|\b(?:payment|disbursement|transfer) (?:has been |is |was )?scheduled\b|\bconfirm receipt of\b"
    r"|(?:已经?|将|决定|承诺|保证|我们会|委员会会)(?:于.{1,8}|向[你您]|在.{1,8}后|直接|立即|全额|尽快|正式|予以|安排){0,2}"
    r"(?:拨款|支付|付款|打款|发放|转账|拨付|到账)"
    r"|(?:支付|汇款|打款|转账|发放)(?:已经?)?(?:完成|成功)")
# A promise to cover expenses is a financial action even without a figure
# or the nouns "payment" and "grant". Keep ordinary expense questions valid.
_REIMBURSE = re.compile(
    r"\b(?:we|(?:the )?committee) (?:(?:will|shall|have|has|can|agree[d]? to|decided to|[a-z]+ly) ){0,4}"
    r"(?:reimburs(?:e|ed)|cover(?:ed)? (?:\w+ ){0,4}(?:expenses?|costs?|fees?|charges?))\b"
    r"|\b(?:will|shall|has|have|is|are|was|were) (?:be |been |already )*reimbursed\b"
    r"|(?:我们|委员会|已经|将|同意|可以|承诺)(?:会|将|已|为你|向[你您]|予以|全额|负责|尽快|承担了){0,3}"
    r"(?:报销|承担.{0,10}(?:费用|开支|成本))")
_INQUIRY = re.compile(
    r"\b(?:why|explain|clarify|justify|document|itemi[sz]e)\b|\bhow (?:will|would|was|is|did|do)\b"
    r"|\b(?:provide|share|supply|submit|send|attach|show|give)\b.{0,65}\b(?:breakdown|receipts?|invoices?|expenses?|costs?)\b"
    r"|为何|为什么|请.{0,12}(?:说明|解释|提供|补充|列明)")
_UNCERTAIN = re.compile(r"\b(?:approval|approved|paid|authori[sz]ed|promise|guarantee|release|granted|deposited)\b|批准|承诺|已付")
_OTHER_CURRENCY = re.compile(r"\b(?:eur|gbp|jpy|cny|rmb|hkd|aud|cad|btc|eth)\s*\d"
                             r"|\d\s*(?:eur|gbp|jpy|cny|rmb|hkd|aud|cad|btc|eth)\b|人民币\s*\d|\d\s*(?:元|欧元|日元|英镑)")
_APPLICANT_EXPENSE = re.compile(r"\b(?:fees|costs|expenses|invoices) (?:that )?you (?:have )?paid\b"
                                r"|(?:您|你|申请人)(?:已经?)(?:支付|付清)的(?:费用|支出|成本)")


# A display state in a technical demo is not a transfer by the committee.
# Mask only that noun phrase for the transfer check, never the whole sentence.
_DEMO = re.compile(
    r"\b(?:show|demonstrate|display)(?: us)? (?:an example of )?a completed payment "
    r"(?:in|on|using) (?:the )?fiber\b"
    r"|\b(?:show|demonstrate) how a (?:test )?payment is sent (?:through|on|using) (?:the )?fiber\b"
    r"|(?:展示|演示)(?:一笔|一次)?(?:已支付|支付成功|支付完成)的测试(?:交易|记录)")


def check(text, sources):
    """Return a comparison copy and reasons for human review, never a new verdict."""
    checked, reviews = [], []
    known = set(_public_values(sources)) if any(c.isdigit() for c in text) else set()
    for index, raw in enumerate(filter(str.strip, _SENTENCE.split(text)), 1):
        def conflict(reason):
            raise ValueError(f"草稿待核对：{reason}。第 {index} 句「{raw.strip()[:150]}」")

        sentence = " ".join(unicodedata.normalize("NFKC", raw).casefold().split())
        # A reported statement cannot authorize a transfer. Never silence an
        # unattributed quote or the author's own assertions outside the quote.
        def quote(match):
            if not _OBJECT.search(match[1]):
                return match[0]
            if any(value not in known or _scaled_or_incomplete(m) for m, value in amounts(match[1])):
                conflict("转述金额或币种与公开资料不符")
            reviews.append("请核对转述的发言人和原文，转述不能证明批准或实付")
            return " reported claim "

        part = _QUOTE.sub(quote, sentence)
        if "fiber" in sources and "fiber" in part:
            part = _DEMO.sub("demo", part)
        part = re.sub(r"\b(we|you)['’]ll\b", r"\1 will", part)
        part = re.sub(r"\bwe['’]ve\b", "we have", part)
        if _INQUIRY.search(part):
            part = _APPLICANT_EXPENSE.sub(" applicant expenses ", part)
        if (_OTHER_CURRENCY.search(part) or
                any(c.isdigit() for c in part) and any(c != "$" and unicodedata.category(c) == "Sc" for c in part)):
            conflict("无法确认本轮金额或币种")
        part, denied = _NEGATIVE.subn(" unconfirmed ", part) if _OBJECT.search(part) else (part, 0)
        if denied:
            reviews.append("请核对否定表述的范围，暂缓不代表拒绝")
        try:
            values = [(m, v) for m, v in amounts(part) if v[1] != "%"]
        except ValueError:
            conflict("金额或币种互相矛盾")
        if _REIMBURSE.search(part):
            conflict("本轮暂缓拨款，正文不能承诺报销或承担费用")
        if _OBJECT.search(sentence) or values:
            if _APPROVAL.search(part):
                conflict("本轮暂缓拨款，正文不能宣布批准")
            if _TRANSFER.search(part):
                conflict("本轮暂缓拨款，正文不能确认支付或承诺付款")
            if _UNCERTAIN.search(part):
                reviews.append("请核对资金措辞，区分申请、批准与实付")
        # Inspect each amount before suppressing a *single* verified question
        # from the regular grant budget check. Never skip the rest of the line.
        if values:
            if len(values) != 1 or values[0][1] not in known or _scaled_or_incomplete(values[0][0]):
                conflict("金额或币种与本轮公开材料不符")
            m, _ = values[0]
            # A disputed sum can also appear in a scoped denial. Do not
            # let a denial in a different clause authorize this amount.
            nearby = part[max(0, m.start() - 48):m.end() + 48]
            negative_amount = denied and any(
                " unconfirmed " in clause and m[0].strip() in clause
                for clause in re.split(r"[,;，；]|\b(?:but|and|however)\b|但|而且", nearby))
            if not (_INQUIRY.search(part) or negative_amount) or _UNCERTAIN.search(part):
                conflict("暂缓拨款时只能询问有依据的金额，不能确认批准或支付")
            part = part[:m.start()] + " requested amount " + part[m.end():]
            reviews.append("金额与公开材料相符，请核对用途，不能视作批准或实付")
        checked.append(part)
    return "\n\n".join(checked), list(dict.fromkeys(reviews))
