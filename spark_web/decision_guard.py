"""Check public wording against a confirmed decision, never infer a decision from prose."""
import re
import unicodedata
from decimal import Decimal

from .execution_decisions import COMBINED, FUNDING, allowed, reply_options, valid_funding

# A grant, an authorization and an actual transfer are three different events.
# Only the separate, transaction-backed payment workflow can announce the last one.
_TRANSFER = re.compile(
    r"已(?:经)?(?:完成|确认|成功|向[你您])?(?:支付|打款|拨付|发放|汇出|转账|付款|到账|转入|转出|拨款)"
    r"|(?:款项|资金|尾款|拨款|首款|中期款)(?:已经?|均已)(?:发出|到账|转出|汇入|到帐)"
    r"|(?:支付|拨付|发放|转账|打款)(?:完毕|完成|成功)"
    r"|(?:请|烦请)(?:核对|确认|查收)(?:到账|收款|款项|付款)|\bconfirm receipt of (?:the )?(?:funds|payment)\b"
    r"|(?:交易哈希|transaction hash|0x[a-f0-9]{64})"
    r"|\b(?:already |been |was |is |have |has |we |committee |% ){1,4}(?:paid|disbursed|remitted)\b"
    r"|\b(?:payment|funds?|installment|tranche|grant|payout|disbursement|transfer|\d+%) "
    r"(?:(?:is|are|was|were|has|have|been|already|now|successfully|will|be) ){0,5}"
    r"(?:sent|issued|released|transferred|wired|completed|processed|received|made|paid|disbursed)\b"
    r"|\b(?:sent|issued|released|transferred|wired|received|paid|disbursed|completed) "
    r"(?:the |your |this |first |next |final |second |third ){0,3}(?:funds|payment|installment|transfer)\b"
    r"(?! (?:request|application|schedule|plan|report|sdk))"
    r"|\b(?:sent|issued|released|transferred|wired|received|paid|disbursed)\b.{0,20}?(?:\d *(?:ckb|usd)\b|[$%])"
    r"|\b(?:we|committee) (?:will|shall) (?:pay|disburse|(?:release|transfer|send) (?:you |the |your |next |final ){0,3}(?:funds|payment|installment|grant))\b"
    r"|\b(?:we|committee) (?:will |shall |have |has )?(?:send|sent|transfer|transferred) (?:you )?[$0-9]"
    r"|(?:将|定于|承诺).{0,12}?(?:支付|打款|拨付|发放|转账|付款|到账)")
_MONEY = re.compile(r"(?:(\$|usd) *)?([+-]?\d{1,12}(?:,\d{3}){0,3}(?:\.\d{1,12})?)"
                    r" *(%|percent\b|usd[ict]?(?![a-z])|ckb(?![a-z])|美元|美金)?")
_FUNDS = re.compile(r"拨款|付款|资助|发放|资金|款项|批准|\b(?:grant|funding|installment|payment|tranche|funds|disbursement|approved|authorized)\b")
_APPLICATION = {"通过": "approve", "有条件通过": "approve", "待定": "defer", "拒绝": "decline"}
_CLOSE = re.compile(r"(?:终止|关停|关闭|中止|停止)(?:对.{1,30}?的|该|本|此)?(项目|资助|拨款)"
                    r"|(项目|资助|拨款)(?:已|已经|正式|现已){0,2}(?:终止|关停|关闭|中止|停止)"
                    r"|\b(?:clos(?:e|ed)|terminat(?:e|ed)|discontinu(?:e|ed)|end(?:ed)?) (?:the |this |your )?"
                    r"(project|grant|funding|support)\b"
                    r"|\b(project|grant|funding|support) (?:(?:is|was|has been|now|officially) ){0,3}"
                    r"(?:closed|terminated|discontinued|ended)\b")
_COMPLETED = re.compile(r"(?:项目|提案)(?:已|已经|正式|现已|顺利){1,2}结项|同意项目结项"
                        r"|\bproject (?:is|was|has been) (?:now |successfully )?complete[d]?\b"
                        r"|\b(?:congratulations on completing|completion approved for) (?:the |this |your )?project\b")
_CLOSE_MATTER = re.compile(r"关闭决定|\bclose(?:d)? (?:the |this )?matter\b")
_COMPLETION_EVIDENCE = re.compile(r"仍需补充材料才能完成结项|结项(?:仍需|待)补充?材料|"
                                  r"\b(?:more|additional) evidence to complete (?:its |the )?final review\b")
_INCOMPLETE = re.compile(r"项目(?:尚未|未|没有)结项|\bproject (?:is|has) not (?:yet |been ){0,2}complete[d]?\b")
_FINAL = re.compile(r"最后通牒|最终通知|最后(?:一次)?(?:机会|警告|提醒)|\b(?:final (?:notice|warning|reminder)|ultimatum|last (?:chance|reminder|warning))\b")
# Match an assertion adjacent to its object, in either direction. A mention of a
# milestone, a proposal or a payment schedule is not by itself an assertion.
_OBJECT = (r"(?P<milestone>里程碑|交付物|(?<!结项)(?<!立项)(?:验收|评审)|(?<![a-z0-9])m\d+(?![a-z0-9])|\b(?:milestone|deliverables?|submission|submitted work|(?<!final )review)\b)"
           r"|(?P<funding>拨款|付款|放款|资金申请|尾款|中期款|款项|\b(?:payment|funding|funds|installment|tranche|disbursement|payout)\b)"
           r"|(?P<completion>结项|\b(?:completion|final review)\b)"
           r"|(?P<application>提案|立项|\b(?:proposal|application)\b)"
           r"|(?P<request>本次申请|这项申请|\brequest\b)")
_ACTION = (r"(?P<defer>暂缓|暂时?不(?:予)?(?:批准|通过|同意|(?=拨款|付款|放款))|待定|\b(?:defer(?:red)?|pending|on hold|hold(?:ing)?|postponed)\b)"
           r"|(?P<decline>(?:不予|不再|不同意|未获|不)(?=拨款|付款|放款)|(?:尚未|未|不|没有|无法)(?:获|予|能)?(?:通过|批准|同意|验收)|拒绝|未达标"
           r"|\b(?:reject(?:ed)?|decline[ds]?|den(?:y|ied)|fail(?:ed|s)?)\b"
           r"|(?:\b(?:not|never|cannot|unable to)|n['’]t) (?:yet |to |been ){0,2}(?:approve[ds]?|pass(?:ed)?|accepted|authorized|meet (?:all |the )?(?:agreed )?(?:acceptance criteria|requirements))\b)"
           r"|(?P<approve>(?:有条件)?通过|批准|同意|验收合格|\b(?:approve[ds]?|pass(?:ed|es)?|accepted|meets? (?:all |the )?(?:agreed )?acceptance criteria|authorize[ds]?)\b)")
_PREFIX = re.compile(
    rf"(?:{_ACTION}) *(?:了|对|委员会|审批|本次|这份|本轮|本期|本|该|此|的|第.期|the |this |our |your |a |"
    rf"for |its decision on |its |requested |current |submitted |grant |project[’']?s? |first |second |third |[0-9.]+% ){{0,4}}(?:{_OBJECT})")
_SUFFIX = re.compile(
    rf"(?:{_OBJECT}) *(?:(?:has |have |was |is |are |been |do |did |does |now |already |successfully |"
    rf"conditionally |remains? |still |assigned a status of |status |review |request |\d+ |已|已经|现已|获得|获|被|审核|评审|验收|正式|申请) *){{0,6}}(?:{_ACTION})")
_MILESTONE = re.compile(r"(?<![a-z0-9])(?:m|milestone *)(\d+)(?![a-z0-9])|里程碑 *(\d+)")
_PART = re.compile(r"[。！？；;]|(?<=[.!?])\s+|[，,](?!\d)|\n\s*\n")
_MARKUP = str.maketrans("", "", "*`_\u200b\ufeff")


def _reject(reason):
    raise ValueError("草稿待核对：" + reason + "，请核对本次决议后再试。")


def _amounts(part, budget):
    # Do not construe build numbers, floor references or test coverage as grants.
    funding = _FUNDS.search(part)
    metric = re.search(r"覆盖率|成功率|测试通过率|\b(?:coverage|success rate|uptime)\b", part)
    for m in _MONEY.finditer(part):
        prefix, number, unit = m.groups()
        if not (prefix or unit):
            continue
        percent = unit in ("%", "percent")
        if percent and not funding and (not budget or metric):
            continue
        if (not valid_funding(budget) or percent != budget.endswith("%") or unit in ("ckb", "usdt", "usdc", "usdi")
                or Decimal(number.replace(",", "")) != Decimal(re.search(r"[\d.]+", budget)[0])):
            _reject("金额、币种或比例与本次拨款决定不符")


def validate_body(text, resolution):
    """Validate model-written prose. System-rendered terms are not model input."""
    decision = (resolution or {}).get("decision")
    application = decision in _APPLICATION
    if not application and not allowed("in_progress", decision):
        return
    options = reply_options(resolution)
    expected = {"application": _APPLICATION.get(decision), "funding": options.get("funding_action")}
    if options.get("reply_matter") == "milestone":
        expected["milestone"] = "approve" if decision in ("通过评审", COMBINED) else "decline"
    if options.get("reply_matter") == "completion":
        expected["completion"] = "approve" if decision == "完成" else "decline"
    milestone = options.get("milestone_id")
    budget = unicodedata.normalize("NFKC", resolution.get("budget") or "").strip() if decision in FUNDING else ""
    body = unicodedata.normalize("NFKC", text).lower().translate(_MARKUP)
    for raw in _PART.split(body):
        part = " ".join(raw.split())
        if not part:
            continue
        if _TRANSFER.search(part):
            _reject("批准拨款不代表已经支付或约定了付款时间")
        if _FINAL.search(part) and options.get("reminder_level") != "final":
            _reject("未确认发送最终通知")
        if (_COMPLETED.search(part) and decision != "完成") or (_INCOMPLETE.search(part) and decision == "完成"):
            _reject("结项状态与本次决议不符")
        if (_COMPLETION_EVIDENCE.search(part) and expected.get("completion") != "decline"
                or _CLOSE_MATTER.search(part) and decision != "关闭"):
            _reject("结项补件或关闭通知与本次决议不符")
        for claim in _CLOSE.finditer(part):
            scope = next(x for x in claim.groups() if x)
            scope = "project" if scope in ("项目", "project") else "funding"
            if (decision != "关闭" or options.get("closure_scope") != scope
                    or re.search(r"(?:未|不|不会|not |never )$", part[max(0, claim.start()-7):claim.start()])):
                _reject("终止对象与本次决议不符")
        if not application:
            _amounts(part.replace("per cent", "percent"), budget)
        for pattern in (_PREFIX, _SUFFIX):
            for claim in pattern.finditer(part):
                matched = claim.groupdict()
                action = next(k for k in ("approve", "decline", "defer") if matched[k])
                subject = next(k for k in ("application", "milestone", "completion", "funding", "request") if matched[k])
                # A bare "your request" must agree with all relevant decisions.
                permitted = set(filter(None, expected.values())) if subject == "request" else {expected.get(subject)}
                if permitted != {action}:
                    _reject("正文的处理事项或结论与本次决议不符")
                if subject == "milestone" and milestone:
                    scope = part[claim.start():claim.end()+22]
                    m = _MILESTONE.search(scope)
                    if m and "M" + (m[1] or m[2]) != milestone:
                        _reject("里程碑期次与本次评审不符")


def validate_edit(document, after):
    """Check the complete affected paragraphs, including words outside the selection."""
    basis = document.get("basis") or {}
    context = basis.get("draft_context") or {}
    fixed = context.get("fixed_decision")
    resolution = basis.get("resolution") or {}
    # Unstructured legacy drafts have neither a reliable scope nor a fixed sentence.
    # Their existing payment and legacy USD confirmation rules still apply.
    recorded = (context.get("draft_situation") or {}).get("recorded_decision")
    if not (fixed or resolution.get("weekly_phase") or recorded):
        return
    before = document["draft_content"]
    if fixed:
        # A surrounding insertion ("not", "~~" etc.) can reverse an intact substring.
        def occurrences(text):
            return ("\n\n" + text.strip() + "\n\n").count("\n\n" + fixed.strip() + "\n\n")
        count = occurrences(before)
        if count and count != occurrences(after):
            _reject("批注不能更改已确认的决议句")
    if not resolution:
        # Votes-only proposal drafts can have a fixed decision without a meeting.
        if context.get("approval"):
            resolution = {"decision": "有条件通过" if context["approval"].get("conditional") else "通过"}
        else:
            resolution = {"decision": (context.get("writing") or {}).get("outcome")}
    # Leave unchanged system-rendered grant schedules and earlier manual edits alone.
    unchanged = set(before.split("\n\n"))
    for paragraph in after.split("\n\n"):
        if paragraph not in unchanged:
            validate_body(paragraph, resolution)
