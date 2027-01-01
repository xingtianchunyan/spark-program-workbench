"""Check public wording against a confirmed decision, never infer a decision from prose."""
import re
import unicodedata
from decimal import Decimal
from collections import Counter

from . import applicant_update, completion_prose, execution_echo, proposal_prose, reply_quality, resubmission

from .committee_writing import public_text
from .execution_decisions import COMBINED, FUNDING, allowed, reply_options, valid_funding
from .execution_replies import CLOSURES, COMPLETIONS

# A grant, an authorization and an actual transfer are three different events.
# Only system-rendered, transaction-backed statements can announce the last one.
_TRANSFER = re.compile(
    r"已(?:经)?(?:完成|确认|成功|向[你您]|全额|全部)?(?:支付|打款|拨付|发放|汇出|转账|付款|到账|转入|转出|拨款|付清|付(?!出|诸))"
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
_PARTIAL = re.compile(r"部分(?:通过|验收)|\b(?:partially (?:approved|accepted)|partial (?:approval|acceptance|completion))\b")
_FULL = re.compile(r"全部(?:通过|完成|验收|达标)|(?:通过|验收|批准)(?:了)?全部交付物"
                   r"|\ball (?:of the |the )?(?:agreed )?deliverables (?:[a-z]+ ){0,3}(?:accepted|complete[d]?|verified)\b"
                   r"|\b(?:accepted|approved) all (?:of )?(?:the )?(?:submitted )?(?:deliverables|work)\b"
                   r"|\b(?:project|work|deliverables) (?:has been |was |is )?(?:fully approved|accepted in full)\b")
_NO_MORE = re.compile(r"不再(?:批准|支付|拨付|发放)?(?:任何|其他|新的)?(?:拨款|款项|资金)|\bno (?:additional|further) (?:funding|payments?)\b")
_NO_SCOPE = re.compile(r"退还(?:已付)?(?:款项|资金|资助)|要求退款|锁帖|\b(?:refund (?:the |your )?(?:funds|grant)|return the funds|lock the thread)\b")
_OTHER_BASE = re.compile(
    r"(?:%|percent|per cent)\s+of\s+(?:the |this |your |a |total |agreed |approved ){0,4}"
    r"(?:remaining|outstanding|unpaid|balance|installment|tranche|milestone|phase)\b"
    r"|(?:剩余|本期|当期|本阶段|本次里程碑|余额|余款|尾款|待付)(?:资助|金额|预算|款项|资金|拨款|总额|部分){0,3}"
    r"\s*的\s*(?:\d+(?:\.\d+)?\s*%|百分之)")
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


# A display state in a technical demo is not a transfer by the committee.
# Mask only that noun phrase for the transfer check, never the whole sentence.
_DEMO = re.compile(
    r"\b(?:show|demonstrate|display)(?: us)? (?:an example of )?a completed payment "
    r"(?:in|on|using) (?:the )?fiber\b|(?:展示|演示)(?:一笔|一次)?(?:已支付|支付成功|支付完成)的测试(?:交易|记录)")
_COST_QUESTION = re.compile(
    r"(?:(?:could|can|would) you |please )?(?:(?:explain |clarify )?why (?:(?:do )?you (?:still )?need "
    r"(?:the |an )?(?:extra |additional )?#|(?:the |an )?(?:extra |additional )?# is (?:still )?(?:needed|required)"
    r"|is (?:the |an )?(?:extra |additional )?# (?:still )?(?:needed|required))"
    r"|(?:provide|share) (?:the )?(?:receipts|invoices|a breakdown) for (?:the |your )?#)"
    r"(?: for (?:hosting(?: and infrastructure)?|infrastructure))?"
    r"|(?:请)?(?:说明|解释)?(?:为何|为什么)(?:还|仍)?需要?(?:额外的?|追加的?)? *#"
    r"|请(?:提供|补充) *# *的?(?:支出|费用)?(?:明细|凭据|发票)")


def clarification_sources(row):
    if row.get("decision") != "待补充说明" or row.get("review_scene") not in ("milestone", "final"):
        return ""
    fields = ("note", "follow_up", "checklist", "request_summary")
    text = "\n".join(public_text(row.get(k) or "") for k in fields)
    return unicodedata.normalize("NFKC", text).lower().translate(_MARKUP)


def transfer_text(part, sources):
    return _DEMO.sub("demo", part) if "fiber" in sources and "fiber" in part else part


def _dollars(text):
    for match in _MONEY.finditer(text):
        prefix, number, unit = match.groups()
        if prefix and not unit and re.match(r"[a-z0-9万亿]", text[match.end(2):match.end(2) + 1]):
            continue
        if unit in ("usd", "美元", "美金") or (prefix and not unit):
            yield match, Decimal(number.replace(",", ""))


def _cost_question(part, sources):
    # A question mark alone cannot authorize an amount. Match the whole
    # question, including the unit, against a value in the public record.
    amounts = list(_dollars(part))
    if len(amounts) != 1:
        return False
    match, value = amounts[0]
    wording = part.replace(match[0].strip(), "#", 1).rstrip("?. ")
    wording = re.sub(r"^\d+[.)、] *", "", wording)
    return (bool(_COST_QUESTION.fullmatch(wording))
            and any(value == quoted for _, quoted in _dollars(sources)))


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
    scene = options.get("review_scene")
    completed = decision == "完成" or decision in COMPLETIONS
    closed = decision == "关闭" or decision in CLOSURES
    expected = {"application": _APPLICATION.get(decision), "funding": options.get("funding_action")}
    if scene:
        expected["funding"] = {"all": "approve", "approve": "approve", "stop": "decline",
                               "defer": "defer"}.get(options.get("funding_action"))
        if scene in ("milestone", "final") and decision != "待定论":
            result = "decline" if closed else "defer" if decision == "待补充说明" else "approve"
            expected["milestone" if scene == "milestone" else "completion"] = result
    elif options.get("reply_matter") == "milestone":
        expected["milestone"] = "approve" if decision in ("通过评审", COMBINED) else "decline"
    if options.get("reply_matter") == "completion":
        expected["completion"] = "approve" if decision == "完成" else "decline"
    milestone = options.get("milestone_id")
    budget = (unicodedata.normalize("NFKC", resolution.get("budget") or "").strip()
              if decision in FUNDING or scene and options.get("funding_action") == "approve" else "")
    sources = clarification_sources(resolution)
    body = unicodedata.normalize("NFKC", text).lower().translate(_MARKUP)
    if decision == "部分通过并结项":
        completion_prose.validate_timing(body)
    for raw in _PART.split(body):
        part = " ".join(raw.split())
        if not part:
            continue
        if _TRANSFER.search(transfer_text(part, sources)):
            _reject("批准拨款不代表已经支付或约定了付款时间")
        if _FINAL.search(part) and options.get("reminder_level") != "final":
            _reject("未确认发送最终通知")
        if scene:
            if _OTHER_BASE.search(part):
                _reject("拨款比例只能以立项总额为基准")
            if _NO_SCOPE.search(part) or (_NO_MORE.search(part) and not closed and decision != "部分通过并结项"):
                _reject("未确认此项资金或后续安排")
            if ((_PARTIAL.search(part) and decision != "部分通过并结项") or
                    (_FULL.search(part) and (closed or decision in ("待补充说明", "部分通过并结项")))):
                _reject("验收范围与本次决议不符")
        if (_COMPLETED.search(part) and not completed) or (_INCOMPLETE.search(part) and completed):
            _reject("结项状态与本次决议不符")
        if (_COMPLETION_EVIDENCE.search(part) and expected.get("completion") not in ("decline", "defer")
                or _CLOSE_MATTER.search(part) and decision != "关闭"):
            _reject("结项补件或关闭通知与本次决议不符")
        for claim in _CLOSE.finditer(part):
            scope = next(x for x in claim.groups() if x)
            scope = "project" if scope in ("项目", "project") else "funding"
            if (not closed or options.get("closure_scope") != scope
                    or re.search(r"(?:未|不|不会|not |never )$", part[max(0, claim.start()-7):claim.start()])):
                _reject("终止对象与本次决议不符")
        if not application and not (sources and _cost_question(part, sources)):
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


# Only manual wording changes to a non-financial request for clarification
# are eligible. Keep the named subject and an explicit reason it is still open.
_FINAL_REVIEW = re.compile(r"\b(?:final|completion) (?:review|assessment|evaluation)\b|结项|最终(?:评审|验收|审核)")
_STAGE_REVIEW = re.compile(r"\bmilestone\b|里程碑|阶段(?:性)?(?:评审|验收|审核)")
_BEFORE_REVIEW = re.compile(
    r"\bbefore (?:we |it |the committee )?(?:can )?(?:complete|completing|finish|finishing|"
    r"wrap(?:ping)? up|finali[sz](?:e|ing)|conclud(?:e|ing)|close|closing)\b"
    r"|\b(?:cannot|can’t|not yet able to|unable to) (?:yet )?(?:finish|complete|conclude|finali[sz]e)\b"
    r"|\b(?:pending|on hold|still open|not yet complete|remains? open)\b"
    r"|(?:评审|验收|审核|结项)(?:完成|结束)?之?前|(?:才能|方可|尚未|尚无法|暂时无法)(?:完成|结束)|暂缓|待补充")
_FOLLOW_UP = re.compile(
    r"\b(?:clarif(?:y|ications?)|improvements?|refinements?|(?:further|additional|more) "
    r"(?:details|information|evidence|materials)|questions?|check with you|confirm with you|"
    r"would like to (?:see|check|confirm|ask)|please (?:explain|provide|share))\b"
    r"|(?:澄清|说明|补充|改进|完善|优化|确认|请教|核实|问题|沟通)")
# The general validator checks statements with explicit decision objects. Also
# guard stand-alone verdicts, payments and new acceptance terms on this path.
_NEW_TERMS = re.compile(
    r"\b(?:mandatory|prerequisite|(?:you|the applicant|the team) must|"
    r"(?:condition of|required for) (?:acceptance|completion))\b"
    r"|\b(?:we|committee) (?:have |has |will |now |already |officially |decided to )*"
    r"(?:approv(?:e[ds]?)|reject(?:ed|s)?|declin(?:e[ds]?)|terminat(?:e[ds]?)|accept(?:ed|s)?|authorize[ds]?)\b"
    r"|\b(?:review|assessment|evaluation|project|milestone|completion) (?:is |was |has |been |now |already |"
    r"successfully |officially )*(?:complete[d]?|approved|rejected|accepted|passed|finished|closed|finali[sz]ed|concluded|over)\b"
    r"|\b(?:completed|finished|wrapped up|finali[sz]ed|concluded|closed) (?:the |this |our |its |your )?"
    r"(?:(?:final|completion|milestone|m\d+) )?(?:review|assessment|evaluation|project)\b"
    r"|\b(?:you|team|applicant) will (?:receive|get) (?:the |remaining |final |next |a )*"
    r"(?:grant|funds|payment|installment|balance|\d+\s*(?:%|percent))"
    r"|(?:同意结项|已(?:经)?结项|批准|关停|终止项目|打款|拨款|必须|务必|强制|(?:验收|结项)(?:的)?(?:必要|前置)?条件)"
    r"|(?:委员会|项目|提案|申请|评审|结项|验收)(?:已|已经|被|决定|正式|顺利|现已)*(?:拒绝|完成了|通过|结束了|关闭)"
    r"|(?:评审|审核|验收|结项)(?:已|已经|正式|现已)+(?:完成|结束)|"
    r"(?:已|已经|现已)(?:完成|结束)(?:本次|本轮|该项目的)?(?:结项|最终|里程碑|m\d+)(?:评审|审核|验收)")
_REVERSED = re.compile(
    r"~~|\b(?:no|never|without|unnecessary|optional|after|rather than)\b"
    r"|\bnot\b(?! yet (?:able to|complete))|(?<!ca)n’t\b|无需|不再|不用|不必|不需要|不想|之后|已完成|已结束")
_PARAGRAPHS = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)*")


def _manual_clarification(after, resolution):
    options = reply_options(resolution)
    stage = options["review_scene"]
    candidates = []
    for block in _PARAGRAPHS.split(after):
        text = " ".join(unicodedata.normalize("NFKC", block).lower().translate(_MARKUP).split()).replace("'", "’")
        if not (_FOLLOW_UP.search(text) and _BEFORE_REVIEW.search(text)):
            continue
        final = bool(_FINAL_REVIEW.search(text))
        numbers = {"M" + (m[1] or m[2]) for m in _MILESTONE.finditer(text)}
        milestone = bool(numbers or _STAGE_REVIEW.search(text))
        if not (final or milestone):
            continue
        if final != (stage == "final") or milestone != (stage == "milestone"):
            _reject("请保留原评审事项，区分结项和里程碑")
        if numbers != ({options["milestone_id"]} if options.get("milestone_id") else set()):
            _reject("请保留本次里程碑期次")
        if (block.lstrip().startswith((">", "`", "~~~", "[quote")) or _REVERSED.search(text)
                or _FUNDS.search(text) or "%" in text or _NEW_TERMS.search(text)
                or re.search(r"拒绝|\b(?:rejected|accepted|terminated|declined|paid|disbursed)\b", text)):
            _reject("请仅调整待补充说明的措辞，保留未完成评审的原意")
        candidates.append(block.strip())
    if len(candidates) != 1:
        _reject("请单独保留一段说明本次评审仍需补充或确认的内容")
    return candidates[0]


def proposal_outcome(context, resolution):
    outcome = context.get("proposal_outcome")
    if not outcome and context.get("fixed_decision"):
        # Drafts created before the explicit outcomes field.
        inferred = resolution.get("decision") or (context.get("writing") or {}).get("outcome")
        if inferred in ("拒绝", "待定") and not resolution.get("review_scene"):
            outcome = inferred
    return outcome


def validate_prose(text, context, resolution, project=""):
    """Check prose outside the authoritative block, including accepted edits."""
    outcome = proposal_outcome(context, resolution)
    if outcome:
        proposal_prose.clean(text, outcome, fixed=context.get("fixed_decision", ""), verify=True)
        applicant_update.validate(text, context)
    else:
        situation = context.get("draft_situation") or {}
        if (reply_quality.applies(context, context.get("writing"))
                and reply_quality.has_review_echo(text, situation, project)):
            _reject("正文重复了本轮评审决定，请保留一处")
        execution_echo.validate(text, context, resolution)


def completion_wordings(document):
    """Return allowed short notices and whether their old opening needs a correction."""
    basis = document.get("basis") or {}
    context = basis.get("draft_context") or {}
    resolution = basis.get("resolution") or {}
    fixed = context.get("fixed_decision")
    situation = context.get("draft_situation") or {}
    if (not fixed or resolution.get("review_scene") != "final"
            or resolution.get("decision") not in ("部分通过并结项", "通过并结项")
            or situation.get("recorded_decision") not in (None, "", resolution["decision"])
            or context.get("kind") == "report" or context.get("notice_format") == "report"
            or (situation.get("reply_options") or {}).get("notice_format") == "report"
            or resolution.get("notice_format") == "report"):
        return (), False
    if completion_prose.requires_regeneration(resolution, fixed):
        return completion_prose.repair_options(resolution, fixed), True
    return completion_prose.equivalents(fixed), False


def _count_block(text, statement):
    return len(re.findall(r"(?:^|\n\n)" + re.escape(statement.strip()) + r"(?=\n\n|$)", text.strip()))


def validate_edit(document, after, *, human_edit=False, approved_wording=False) -> str | None:
    """Validate changed paragraphs and return the exact new decision when reworded."""
    basis = document.get("basis") or {}
    context = basis.get("draft_context") or {}
    fixed = context.get("fixed_decision")
    resolution = basis.get("resolution") or {}
    # Unstructured legacy drafts have neither a reliable scope nor a fixed sentence.
    # Their existing payment and legacy USD confirmation rules still apply.
    recorded = (context.get("draft_situation") or {}).get("recorded_decision")
    if not (fixed or context.get("fixed_funding") or resolution.get("weekly_phase") or recorded):
        return
    before = document["draft_content"]
    can_rephrase = (human_edit is True and fixed and not context.get("fixed_funding")
                    and resolution.get("decision") == "待补充说明" and recorded in (None, "", "待补充说明")
                    and resolution.get("review_scene") in ("final", "milestone"))
    replacement = None
    variants = ()
    outcome = proposal_outcome(context, resolution)
    if human_edit and fixed and outcome in ("拒绝", "待定") and not context.get("fixed_funding"):
        blocks = [block.strip() for block in _PARAGRAPHS.split(after)]
        count = blocks.count(fixed.strip())
        if count > 1:
            _reject("请只保留一处本轮立项决定")
        if not count:
            replacement = proposal_prose.manual_decision(blocks, outcome, fixed)
    elif can_rephrase:
        blocks = [block.strip() for block in _PARAGRAPHS.split(after)]
        if blocks.count(fixed.strip()) != 1:
            replacement = _manual_clarification(after, resolution)
    elif fixed or context.get("fixed_funding"):
        # A surrounding insertion ("not", "~~" etc.) can reverse an intact substring.
        variants, needs_repair = completion_wordings(document)
        if variants:
            # Match the whole block, including every payment paragraph. A second
            # copy of even just its opening is not an alternative wording.
            choices = (fixed, *variants)
            hits = [v for v in choices if _count_block(after, v)]
            openings = {v.split("\n\n", 1)[0] for v in choices}
            if (_count_block(before, fixed) != 1 or len(hits) != 1
                    or sum(p.strip() in openings for p in _PARAGRAPHS.split(after)) != 1):
                _reject("请完整保留一处结项决定和资金明细，可在整段前后补充理由")
            if hits[0] != fixed and (approved_wording or (human_edit and not needs_repair)):
                replacement = hits[0]
        for statement in filter(None, (fixed, context.get("fixed_funding"))):
            expected = replacement if replacement and statement == fixed else statement
            count = _count_block(before, statement)
            if count and count != _count_block(after, expected):
                _reject("不能更改已确认的决议句或资金明细")
    if not resolution:
        # Votes-only proposal drafts can have a fixed decision without a meeting.
        if context.get("approval"):
            resolution = {"decision": "有条件通过" if context["approval"].get("conditional") else "通过"}
        else:
            resolution = {"decision": (context.get("writing") or {}).get("outcome")}
    # Leave unchanged system-rendered grant schedules and earlier manual edits alone.
    unchanged = Counter(_PARAGRAPHS.split(before))
    guard_invitation = False
    if outcome and not human_edit:
        # Reuse only the archived committee material. A forum quote, a
        # knowledge hit or the text of a proposed rewrite is not authority.
        from .meeting_agenda import OPINION_GROUP
        if outcome == "拒绝":
            # Old generated flags may have misread a negative note. Recheck the
            # archived resolution for comment replacements, without changing it.
            if basis.get("resolution"):
                guard_invitation = not resubmission.authorization(resolution)[0]
            else:
                guard_invitation = not (context.get("writing") or {}).get("invitation")
        authority = {"N1": {"text": public_text(str(resolution.get("note") or ""))}}
        for index, row in enumerate((basis.get("committee_opinions") or {}).get("items", [])):
            if (OPINION_GROUP.get(row.get("decision")) == outcome
                    and row.get("username") in (context.get("writing") or {}).get("candidates", [])):
                authority[f"C{index}"] = {"text": public_text(row.get("note") or "")}
    for paragraph in _PARAGRAPHS.split(after):
        if unchanged[paragraph]:
            unchanged[paragraph] -= 1
        else:
            if variants and replacement and paragraph == replacement.split("\n\n", 1)[0]:
                # The new template opening was matched as part of the complete block above.
                continue
            validate_body(paragraph, resolution)
            if fixed and paragraph.strip() != replacement:
                if fixed in paragraph:
                    _reject("请只保留一处正式决定，并与其他文字分段")
                validate_prose(paragraph, context, resolution)
                if outcome and not human_edit:
                    if guard_invitation and resubmission.check_sentences(paragraph, None) != paragraph.strip():
                        _reject("批注改写不能新增未经授权的重提邀请")
                    proposal_prose.check_referral(paragraph, authority)
            if can_rephrase:
                normalized = unicodedata.normalize("NFKC", paragraph).lower().translate(_MARKUP)
                if _NEW_TERMS.search(" ".join(normalized.split())):
                    _reject("待补充说明不能改为其他结论、付款安排或新的强制条件")
    return replacement
