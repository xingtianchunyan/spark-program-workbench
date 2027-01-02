"""Evidence for In-progress reviews. Suggestions never create votes or authorize funds."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import hashlib
import re

from . import first_payment, funding_notices, lifecycle, project_tracking, report_periods, review_requests
from . import request_language as language, review_amendments
from .forum import clean_html
from .meeting_agenda import BEIJING

_DEFAULTS = dict(first_days=7, late_days=7, strong_cycles=2, final_reminders=2,
                 encourage_cycles=4, encourage_cooldown=4)
_DATES = ("agreed_start", "first_payment_date", "first_due_date")


def _day(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        day = (stamp.astimezone(BEIJING) if stamp.tzinfo else stamp).date()
        return day if 2000 <= day.year <= 2100 else None
    except (ValueError, OverflowError):
        return None


def _read(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def _save(conn, key, data):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                 (key, json.dumps(data, ensure_ascii=False, separators=(",", ":"))))


def defaults():
    return dict(_DEFAULTS)


def settings(conn, topic=""):
    base = {**_DEFAULTS, **_read(conn, "execution_settings:")}
    return {**base, **_read(conn, "execution_settings:" + str(topic))} if topic else base


def save_settings(conn, data, topic=""):
    """Apply a partial override. Empty values remove the override."""
    if not isinstance(data, dict) or topic and not re.fullmatch(r"[1-9]\d{0,14}", str(topic)):
        raise ValueError("请核对项目和提醒设置")
    key = "execution_settings:" + str(topic or "")
    values = _read(conn, key)
    for field, value in data.items():
        if field in _DATES and topic:
            if value not in (None, "") and (not _day(value) or str(_day(value)) != value or not "2000" <= value[:4] <= "2100"):
                raise ValueError("请按 YYYY-MM-DD 填写约定日期")
        elif field in _DEFAULTS:
            if value not in (None, ""):
                if not re.fullmatch(r"[0-9]{1,3}", str(value)) or not 1 <= int(value) <= 365:
                    raise ValueError("天数、周期和提醒次数均须为 1 至 365 的整数")
                value = int(value)
        else:
            raise ValueError("未知的执行跟进设置")
        if value in (None, ""):
            values.pop(field, None)
        else:
            values[field] = value
    _save(conn, key, values)
    return settings(conn, topic)


# Match action requests, not mentions of funding in a progress update. Quoted
# instructions from other people and code blocks are removed before matching.
_ASK = re.compile(r"请|申请|希望|请求|能否|提交|恳请|烦请|要求|可否|想要|待评审|"
                  r"\b(?:request(?:ing)?|please|apply(?:ing)?|would like|ask(?:ing)?|"
                  r"can you|can (?:the )?committee|could you|could (?:the )?committee|submit(?:ting)?|for review|ready for|seek(?:ing)?|kindly)\b", re.I)
_NEGATED = re.compile(r"(?:暂不|无需|暂未|未曾|并非|不必|不再|没有申请|不用|不申请|未到|下周再|计划将|将来|之后再|后会申请|将申请)|"
                      r"\b(?:no|not|without|won't|don't|plan to|will request|next week I will)\b", re.I)
_FINAL = re.compile(r"结项|尾款|最终验收|最终评审|剩余(?:全部)?(?:资金|款项|拨款)|"
                    r"\b(?:final (?:review|acceptance|delivery|deliverables?|payment|payout|installment|disbursement|funds?|tranche)|"
                    r"project (?:completion|closure|closeout)|(?:remaining|outstanding) (?:grant|funds?|funding|balance|payment)|request(?:ing)? (?:the )?balance)\b", re.I)
_REVIEW = re.compile(r"评审|审查|验收|审核|复核|\breview\b|\bacceptance\b|\bapproval\b", re.I)
_PAY = re.compile(r"请款|拨款|拨付|发放|放款|打款|资金|付款|支付(?!请求|模块|接口|通道|功能|系统|服务|场景|流程|协议|组件|工具|按钮|页面|\s*SDK)|"
                  r"款项|尾款|中期款|\b(?:payment|payout|funds?|funding|"
                  r"disburs(?:e|ement)|instal{1,2}ment|tranche|(?:remaining|outstanding) (?:grant|balance))\b|"
                  r"\b(?:release|pay|transfer)\s+(?:(?:the|next|remaining|final|another)\s+){0,2}"
                  r"(?:\d+(?:[,，]\d{3})*(?:\.\d+)?\s*(?:[%％]|CKB\b|USD[IT]?\b)|(?:\$|CKB|USD[IT]?)\s*\d)", re.I)
_PAY_REFERENCE = re.compile(r"(?:不|未|无需|暂缓|计划|准备|下周|将|已经?|此前|之前|上次|上周)(?:再|会)?请款|"
                            r"请款(?:金额)?(?:不变|保持原|不改|已|记录|历史|流程|地址)|(?:不需要|没有|并未|不要|不会).{0,8}(?:更正|调整|修改|变更).{0,8}请款|"
                            r"(?:请勿|请不要|请先别|暂缓|上次已申请|此前已申请).{0,18}"
                            r"(?:拨付|发放|支付|拨款|放款|打款|付款|款项|资金|请款)|"
                            r"已(?:经)?(?:收到|到账|收款|支付|拨付|发放|打款)")
_PREVIOUS_RECEIPT = re.compile(r"[(（](?:首款|上次|此前|之前|上一笔|第一笔|前一笔)[^()（）]{0,48}[)）]")
# "the original $1,600 request" is the object of a comparison, even when
# "funding" appears elsewhere in the sentence. Keep independent action verbs
# (e.g. "please process my previous funding request") and the original excerpt.
_PAST_REQUEST = re.compile(
    r"\b(?:original|previous|prior|earlier)\s+"
    r"(?:(?:[$＄]?\d[\d.,]*|USD[IT]?|CKB|grant|funding|payment|payout)\s+){0,3}request\b", re.I)
_CHANGE = re.compile(r"延期|延长.{0,8}(?:期限|周期|日期|工期|时间)|(?:推迟|延后).{0,8}(?:交付|截止|验收)|"
                     r"(?:调整|变更|缩减|修改).{0,8}(?:范围|交付物|里程碑|预算|工期|截止日期)|"
                     r"(?:范围|交付物|里程碑|预算|工期).{0,6}(?:调整|变更)|"
                     r"\b(?:(?:time|deadline|project|week|day|month|an) extension|extension (?:to|of|for|request)|"
                     r"(?:extend|postpone|move|push back).{0,35}(?:deadline|timeline|delivery|milestone)|"
                     r"(?:adjust|change|reduce|revise|modify).{0,35}(?:scope|deliverables?|milestones?|budget)|"
                     r"(?:scope|budget|milestone) (?:change|adjustment|revision|reduction))\b", re.I)
_QUESTION = re.compile(r"能否|如何|请问|是否可以|[?？]|\b(?:could you|can the committee|please (?:confirm|advise))\b", re.I)
_QUERY = re.compile(r"\?[a-z_][\w.%-]*(?:\[\])?=[^\s)）？?]*", re.I)
_OFFER = re.compile(
    r"(?:\b(?:can|could|will|would|may|might|plan to|intend to|going to|happy to|offer to)|['’]ll)\s+"
    r"(?:also |then |later )?(?:share|send|provide|submit|apply|request|present|prepare|be submitting)\b|"
    r"(?:可以|可在|愿意|稍后|之后|后续|将会?|我(?:们)?会|打算|计划|下次|拟于).{0,18}(?:分享|提供|提交|发送|送审|申请)", re.I)
_FOLLOW_UP = re.compile(
    r"\b(?:any (?:updates?|response|news|feedback) (?:on|from|for|regarding)|"
    r"(?:appreciate|request(?:ing)?|provide|share|like) (?:an? |some )?(?:status |progress )?update (?:on|about|regarding)|"
    r"(?:please|could you|can you|kindly|follow up).{0,80}(?:explain|clarify|confirm|check) (?:how|when|whether|why|if)|"
    r"(?:request|please|what is|could you|can you).{0,28}status of (?:my |the )?(?:payment|review))\b|"
    r"何时|什么时候|能否告知|请(?:帮忙)?(?:解释|说明|确认|告知|核对).{0,20}(?:进度|金额|原因|时间|情况)", re.I)
_FEEDBACK = re.compile(r"\b(?:feedback|input|advice|suggestions?) (?:on|about|regarding)\b|"
                       r"征求.{0,15}(?:意见|建议)|(?:流程|安排|方案).{0,10}(?:意见|建议)", re.I)
_MATERIAL = re.compile(r"补充(?:材料|说明|证据)|逐项(?:回复|说明)|整改措施|"
                       r"(?:已(?:经)?|按要求|依要求)(?:按要求|重新|已)?(?:补件|补交|补充|上传(?:了)?附件)|"
                       r"\b(?:point by point|remedial measures|as requested|additional evidence|in response to your|"
                       r"(?:attached|uploaded|provided|submitted) (?:the )?(?:requested|additional) (?:files?|materials?|documents?|attachments?))\b", re.I)
_ANSWER = re.compile(r"(?:答复如下|回复如下|计算方式如下|经核对.{0,16}(?:金额|计算)|"
                     r"\b(?:in answer to your question|the calculation is as follows)\b)", re.I)
_INTERIM = re.compile(r"稍后|尚未|待讨论|待确认|下周再|将.{0,12}回复|"
                      r"\b(?:will (?:reply|respond|discuss|review)|under review|not yet|still pending)\b", re.I)
_EVIDENCE = re.compile(r"交付|阶段目标|验收|里程碑|补充|演示|测试|报告|录屏|仓库|提交记录|"
                       r"\b(?:M\d+|milestones?|deliverables?|scope|checklist|demo|tests?|video|evidence|documentation|"
                       r"repository|report|recording|walkthrough|release notes|proof|logs?|clarification|results?)\b", re.I)
_RECEIPT = re.compile(r"收款地址|钱包地址|已收(?:款|到)|确认收到|确认收款|(?:payment|funds?) received|"
                      r"received (?:the |your )?(?:payment|funds?|transfer)|wallet address|ckb1[a-z0-9]{20,}", re.I)
_COURTESY = re.compile(r"(?:(?:收到|好的|了解|明白)(?:了)?\s*)?(?:非常|十分)?(?:谢谢|感谢)"
                       r"(?:大家|各位委员|各位|委员会|您|你)?(?:的?(?:支持|回复|反馈|帮助|解答)|了)?|"
                       r"(?:thanks|thank you) i appreciate it|"
                       r"(?:thanks?|thank you|great|got it|noted|ok(?:ay)?|好的|收到|明白|了解)"
                       r"(?: (?:so much|very much|again|all|everyone|team|for (?:the |your )?(?:update|reply|feedback|support|clarification))|"
                       r"了|明白了|知道了)?", re.I)
# Ignore only Talk's own inline emoji markup, never attachments or ordinary images.
_TALK_EMOJI = re.compile(
    r'<img src="https://talk\.nervos\.org/images/emoji/[\w+-]+/[\w+-]+\.png(?:\?v=\d+)?"'
    r'(?: title=":[\w+-]+:")? class="emoji"(?: alt=":[\w+-]+:")?'
    r'(?: loading="lazy")?(?: width="\d+" height="\d+")?\s*/?>')
_ASK_INFO = re.compile(r"补充(?:说明|材料|证据)|请.{0,16}(?:澄清|提供|说明|补件|补交)|"
                       r"\b(?:please|could you|need you to).{0,32}(?:clarify|provide|share|explain|submit)\b", re.I)
_REMIND = re.compile(r"提醒.{0,20}更新|催更|请.{0,18}(?:更新|汇报进度)|"
                     r"\b(?:(?:update|progress report) reminder|(?:reminder|overdue|please|could you).{0,50}(?:update|progress report))\b", re.I)
_ENCOURAGE = re.compile(r"感谢.{0,20}(?:持续|稳定|定期)更新|继续加油|"
                        r"\b(?:keep up the good work|great progress|thanks? for (?:the |your )?(?:regular|consistent) updates)\b", re.I)
_TRANSFER_DATE = re.compile(rf"(?:{first_payment._PAID.pattern})\s*(?:on|于|日期[：:]?)\s*(20\d\d-\d\d-\d\d)(?!\d)", re.I)
_PAID_ON = re.compile(r"已于\s*(20\d\d-\d\d-\d\d)\s*(?:发放|支付|转账|拨付|打款)")
_SCOPE = re.compile(r"同意.{0,12}(?:调整|变更|缩减|新增)|确认.{0,10}交付范围|"
                    r"(?:approv(?:e|ed)|agreed?).{0,24}(?:adjustment|change|revised scope|reduction)", re.I)


# A progress update can quote user prompts or contain terminal escape
# sequences. Remove those examples before splitting at a question mark.
_QUOTE = r'["“「『][^"”」』\n]{1,200}["”」』]'
_EXAMPLE = re.compile(
    r'(?:用户(?:提问|问|询问)|(?:Bot|机器人)(?:会)?(?:主动)?反问|示例|例如|(?:the )?user (?:asks?|asked))'
    r'[ \t:：*]*' + _QUOTE + r'(?:[ \t]*(?:或|or)[ \t]*' + _QUOTE + r'){0,3}', re.I)
_ANSI = re.compile(r'(?:\\x1[bB]|\x1b)\[\?\d+[hl]')
_LESSON = re.compile(r'\b(?:learning path|technical decisions?|tutorial|lessons?|chapter)\b', re.I)
_TITLE = re.compile(r'^[ \t]*\d+(?:\.\d+)*\.?[ \t]+(?:why|what|who|how)\b[^?\n]{1,124}\?[ \t]*$', re.I | re.M)
_ADDRESSED = re.compile(
    r'请问|请教|您|你们|贵方|能否(?:请|帮)|'
    r'\b(?:you|your|committee|I|we|please|grant|payout|payment|review)\b|@[\w.-]+', re.I)
_NARRATIVE = re.compile(
    r'(?:验证|测试|检测|研究|探索|检查|观察|解决|示例|演示|展示|记录|文档(?:中|增加|说明)|教程|分析|介绍|描述|总结|学习|'
    r'评估|讨论|解释|实现|修复|调试|排查|讲解|原理|核实了).{0,48}(?:能否|如何|是否可以|何时|什么时候)|'
    r'^(?:测试用例|示例|自测|技术问题|测试问题|用例|FAQ|Example|Test case)\s*[:：]', re.I)
_PROCESS = re.compile(
    r'(?:能否|如何|是否可以|何时|什么时候).{0,24}(?:提交|申请|联系|回复|确认|提供|安排|到账|发放|审批|复核|'
    r'验收|拨付|评审|拨款|收到|延期|调整|补交|补充|领取|参加)|'
    r'(?:委员|评审|申请|补件|验收|拨款|款项|请款|付款|尾款).{0,16}(?:何时|什么时候|是否可以|能否|如何)')


def _asks_question(clause, follow_up):
    if follow_up and follow_up[0] not in ("何时", "什么时候"):
        return True
    if not follow_up and not _QUESTION.search(clause):
        return False
    if re.search(r"请问|请教|能否请|请委员|想(?:问|确认|了解)", clause):
        return True
    if _NARRATIVE.search(clause):
        return False
    # A bare "how" or "whether" often describes a technical choice. Keep
    # process and timing requests even in the absence of punctuation.
    return "?" in clause or "？" in clause or bool(_PROCESS.search(clause) or _ADDRESSED.search(clause))


def _without_examples(text):
    text = _ANSI.sub("", _EXAMPLE.sub("\n", text))
    if _LESSON.search(text):
        text = _TITLE.sub(lambda m: m[0] if _ADDRESSED.search(m[0]) else "\n", text)
    return text


def is_courtesy(text, post=None):
    """A whole acknowledgement only. Rich material may have been stripped by applicant_text."""
    raw = (post or {}).get("cooked") or (post or {}).get("raw") or ""
    raw = _TALK_EMOJI.sub("", raw)
    if (re.search(r"<(?:pre|code|img|video|audio|a)\b|upload://|`", raw, re.I)
            or re.search(r"[/`<>\[\]#?？]|https?:|upload:", text, re.I)):
        return False
    plain = " ".join(re.sub(r"@[\w.-]+|[\W_]+", " ", text).split())
    return bool(_COURTESY.fullmatch(plain))


def _intent(text, *, payment_parts=None):
    flags = set()
    excerpts = []
    # URL query strings, GitHub issue titles and PR shorthand are not questions
    # or requests for payment.
    prose = _QUERY.sub("", re.sub(r"https?://\S+|\bpull requests?\b", "", language.prose(text), flags=re.I))
    prose = _without_examples(prose)
    previous_review = False
    for separator, clause in language.clauses(prose):
        # A leading request may govern the adjacent, explicitly coordinated
        # payment verb only. Reset even on an empty or negated intervening clause.
        linked = previous_review and separator in (",", "，") and language.coordinated_payment(clause)
        previous_review = False
        if not clause.strip() or _NEGATED.search(clause):
            continue
        current = set()
        follow_up = _FOLLOW_UP.search(clause)
        question = _asks_question(clause, follow_up)
        actions = _PAST_REQUEST.sub("", clause)
        if not question:
            # "测试支付请求能否转发" has neither a grant request nor an
            # imperative. Keep any separate "请验收" or "请拨付" actionable.
            actions = actions.replace("能否", "").replace("支付请求", "")
        if not (follow_up or _OFFER.search(clause) or _FEEDBACK.search(clause)) and (
                linked or _ASK.search(actions) or re.search(
                r"\b(?:review|payout|payment|disbursement|extension|scope change) request\b", actions, re.I)):
            if _CHANGE.search(clause):
                current.add("change")
            if _FINAL.search(clause):
                current.add("final")
            # A parenthesized receipt for an earlier installment is not the
            # status of the current request. Retain it in the verbatim excerpt.
            payment_text = _PREVIOUS_RECEIPT.sub("", clause)
            if _PAY.search(payment_text) and not _PAY_REFERENCE.search(payment_text):
                current.add("payment")
                if payment_parts is not None:
                    payment_parts.append(review_requests.requested_part(clause, post=prose))
            if _REVIEW.search(clause):
                current.add("review")
        if question:
            current.add("question")
        if linked and "payment" in current:
            excerpts[-1] += separator + clause.rstrip()
        elif current - flags or "payment" in current or "review" in current:
            excerpts.append(clause.strip())
        previous_review = "review" in current
        flags.update(current)
    if "payment" in flags and re.search(r"(?:已完成(?:了)?(?:全部|所有)(?:项目|交付)|"
                                        r"completed (?:the project|all (?:the )?(?:milestones|deliverables)))", prose, re.I):
        flags.add("final")
    if not flags and language.retest(prose):
        flags.add("question")
        excerpts.append(" ".join(text.split())[:230])
    return sorted(flags), language.amount_excerpt(" · ".join(excerpts), 320)


def _legacy_event(event):
    """Only reconsider known false positives in pre-2.37.7 excerpts, never rewrite stored observations."""
    if not event.get("applicant") or event.get("intent_version") or not event.get("flags"):
        return event
    excerpt = event.get("summary", "")
    if not (_QUERY.search(excerpt) or _OFFER.search(excerpt) or _FOLLOW_UP.search(excerpt)):
        return event
    flags, text = _intent(excerpt.replace(" · ", "\n"))
    # Old excerpts can be truncated. A missing keyword is not proof a payment request went away.
    if set(event["flags"]) & {"payment", "final"}:
        return event
    return dict(event, flags=flags, summary=text or excerpt, supplement=True, legacy_reference=True)


def applicant_text(post):
    """Discard quotes; include hyperlink targets so an edited demo link invalidates old evidence."""
    cooked = post.get("cooked") or post.get("raw") or ""
    cleaned = re.sub(r"<(aside|blockquote|pre)\b[^>]*>.*?</\1>|^>[^\n]*", "", cooked, flags=re.I | re.S | re.M)
    text = clean_html(cleaned)
    links = re.findall(r"""\bhref=["'](https?://[^"'<>\s]+)["']""", cleaned, re.I)
    return "\n".join([text, *(link for link in dict.fromkeys(links) if link not in text)]).strip()


def request_digest(text):
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def _first_transfer_date(text, posted):
    """A payment notice alone is not a dated start for follow-up."""
    dates = set()
    for clause in re.split(r"[。！!；;\n]|(?<=[.?？])\s+", text):
        if not (first_payment._FIRST.search(clause) or "首款" in clause):
            continue
        if first_payment._NUMBERED.search(clause) or first_payment._NOT_PAID.search(clause):
            continue
        transfer = _PAID_ON.search(clause) or _TRANSFER_DATE.search(clause)
        if transfer and posted and (paid := _day(transfer[1])) and paid <= posted:
            dates.add(transfer[1])
    return dates.pop() if len(dates) == 1 else ""


def _amendment(event, text):
    change = review_amendments.identify(_without_examples(text))
    if not change:
        return event
    return dict(event, amendment=change[0], courtesy=False, summary=change[1])


def observe(posts, author, project, *, incomplete=False):
    """Keep compact facts from *all* floors so replies beyond the last five survive."""
    from . import review_impact
    events = []
    for post in sorted(posts, key=lambda p: p["post_number"]):
        floor = post["post_number"]
        if post.get("deleted_at") or post.get("user_deleted") or post.get("hidden"):
            continue
        user = (post.get("username") or "").lower()
        if user != author and user not in project_tracking.COMMITTEE_USERS:
            continue
        text = applicant_text(post)
        day = _day(post.get("created_at"))
        event = dict(floor=floor, date=str(day or ""), applicant=user == author)
        reply = post.get("reply_to_post_number")
        if type(reply) is int and 0 < reply < floor:
            event["reply_to"] = reply
        if user == author:
            event["digest"] = request_digest(text)
            event["delivery_digest"] = review_impact.delivery(text)
        if floor != 1 and user == author:
            parts = []
            flags, excerpt = _intent(text, payment_parts=parts)
            material = [line for line in re.split(r"[\n。]|(?<=\.)\s+", text)
                        if (_EVIDENCE.search(line) or _MATERIAL.search(line)
                            or "https://" in line and not _RECEIPT.search(line))
                        and not (_NEGATED.search(line) or _OFFER.search(line) or _QUESTION.search(_QUERY.sub("", line))
                                 or report_periods._PROMISE.search(line))]
            explicit = any(_MATERIAL.search(line) for line in material)
            event.update(report_periods.report_evidence(text, flags, supplement=explicit))
            progress = event["progress"]
            if progress:
                event["posted_at"] = str(post.get("created_at") or "")
            supplement = event["report_kind"] not in ("reference", "receipt", "promise") and bool(material)
            # The bare word "report" in a heading is not a proof of delivery.
            if supplement and event["report_kind"] == "report" and not explicit:
                event["routine_heading"] = all(
                    not _EVIDENCE.search(re.sub(r"\bweekly (?:progress )?report\b|每周报告|周报告", "", line, flags=re.I))
                    and "://" not in line for line in material)
            event.update(flags=flags, intent_version=5, updated=post.get("updated_at") or post.get("created_at") or "",
                         courtesy=not flags and not progress and is_courtesy(text, post=post),
                         summary=excerpt or " ".join(text.split())[:230], supplement=supplement,
                         explicit_material=explicit)
            event = _amendment(event, text)
            if explicit and not flags:
                targets = review_amendments.pointers(text)
                if reply := event.get("reply_to"):
                    targets = sorted(set(targets) | {reply})
                if len(targets) == 1 and targets[0] < floor:
                    event["supplement_for"] = targets[0]
                elif targets:
                    event["conflicting_targets"] = True
            if flags == ["question"]:
                event.update(_context(text))
            if "payment" in flags:
                event["part"] = parts[0] if len(parts) == 1 else ""
        elif user != author:
            event.update(notice_digest=request_digest(user + " " + text),
                         posted_at=str(post.get("created_at") or ""))
            if event.get("reply_to") and (answer := language.answer(text)):
                event["topic_answer"] = answer
            # Retain compact, topic-scoped committee evidence for notices which
            # predate draft tracking. Never scan an applicant's confirmation.
            if floor > 1 and (notice := funding_notices.extract(text)):
                event["funding_notice"] = notice
            first = bool((first_payment._FIRST.search(text) or "首款" in text) and
                         (_PAID_ON.search(text) or first_payment._PAID.search(text))
                         and not first_payment._UNCONFIRMED.search(text))
            if first:
                event["first_payment"] = _first_transfer_date(text, day)
                if event["first_payment"]:
                    event["explicit_transfer_date"] = True
            if _SCOPE.search(text):
                event["scope"] = True
            if lifecycle.event_status(text) == "In-Progress":
                event["approval"] = True
            elif not first:
                if _REMIND.search(text):
                    event["decision"] = "提醒更新"
                elif _ENCOURAGE.search(text):
                    event["decision"] = "肯定与鼓励"
                elif _ASK_INFO.search(text):
                    event.update(decision="待补充说明", follow_up=" ".join(text.split())[:360])
                elif not _NEGATED.search(text) and re.search(r"(?:里程碑|M\d+).{0,12}(?:已通过|验收通过)|"
                               r"\bapproved (?:the |this )?(?:deliverables|milestone|installment)\b", text, re.I):
                    event["decision"] = "通过评审"
                elif (event.get("reply_to") and _ANSWER.search(text) and not _INTERIM.search(text)
                      and not event.get("funding_notice")):
                    event["decision"] = "回应问题"
        if floor == 1 or event.get("approval") or event.get("scope") or event.get("supplement") or event.get("flags"):
            lines = [" ".join(line.split())[:200] for line in text.splitlines()
                     if _EVIDENCE.search(line) or _SCOPE.search(line)]
            links = re.findall(r'https?://[^\s"<>]{1,240}', text)
            event["materials"] = list(dict.fromkeys(lines[:4] + links[:3]))
        events.append(event)
    fields = ("agreed_start", "first_payment_date", "update_date", "update_schedule", "manual_update_weekdays",
              "repository_url", "demo_url", "acceptance_criteria")
    tracking = {key: project[key] for key in fields if project.get(key)}
    now = datetime.now(BEIJING)
    source = dict(events=events, tracking=tracking, incomplete=incomplete, observed=now.date().isoformat())
    if any(isinstance(s, dict) and s.get("confirmed") is True and s.get("time")
           for s in tracking.get("update_schedule", [])):
        source["observed_at"] = now.isoformat(timespec="seconds")
    return source


def _timing(events, tracking, policy, now, result, observed_at=None):
    # Old execution_history may contain a synthetic start_date. Correcting a
    # stage can make the dates differ, but cannot turn it into an agreement.
    start = _day(policy.get("agreed_start") or tracking.get("agreed_start"))
    basis = "约定开始日期"
    approved = max((e["floor"] for e in events if e.get("approval")), default=1)
    if not start:
        start = _day(policy.get("first_payment_date") or tracking.get("first_payment_date"))
        basis = "首款实际发放日期"
    if not start:
        # A legacy observation contains only the extracted date, not enough
        # text to distinguish a first transfer from a later payment or a plan.
        anchor = next((e.get("date") for e in events if e["floor"] == approved), "")
        transfers = {e["first_payment"] for e in events if e.get("explicit_transfer_date")
                     and e.get("first_payment") and e["floor"] >= approved}
        if len(transfers) == 1 and anchor and min(transfers) >= anchor:
            start = _day(transfers.pop())
    if not start:
        result["warning"] = "缺少约定开始日和实际首款日期，暂不推断逾期"
        return
    result.update(start_date=str(start), start_basis=basis)
    due = _day(policy.get("first_due_date") or tracking.get("update_date"))
    if policy.get("first_due_date") and due and due < start:
        result.update(warning="首次应更新日早于开始日，请核对", quiet=False, recommendation="")
        return
    valid = [e for e in events if e["floor"] > approved and e.get("date") and str(start) <= e["date"] <= str(now)]
    if any((e.get("applicant") or e.get("progress")) and not e.get("report_kind") for e in valid):
        result.update(warning="旧记录缺少周报归属依据，请刷新后核对", recommendation="")
        return
    cycles = {}
    try:
        schedule = report_periods.weekly_schedule(tracking, start, due if due and due >= start else None)
        for event in valid:
            if event.get("progress") and event.get("report_kind") == "report":
                cycles.setdefault(schedule.cycle(event), event)
    except ValueError as exc:
        result.update(warning=str(exc), recommendation="")
        return
    current = max(cycles, default=-1)
    last = cycles.get(current, {})
    result["last_update"] = last.get("date", "")
    deadline = schedule.deadline(current + 1)
    next_due = deadline.date()
    if schedule.clock:
        result["due_at"] = deadline.isoformat(timespec="minutes")
    result["due_date"] = str(next_due)
    gap = (now - next_due).days
    if schedule.clock:
        # Do not start the next full day of grace at Beijing midnight when
        # the agreement specifies a later hour. Never read the live clock.
        instant = datetime.combine(now, datetime.min.time(), BEIJING)
        if _day(observed_at) == now:
            observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
            if observed.tzinfo:
                instant = observed
        gap = (instant - deadline).days
    reminders = [e for e in valid if e.get("decision") == "提醒更新"
                 and e["floor"] > last.get("floor", 1)]
    if gap >= policy["late_days" if last else "first_days"]:
        if reminders and (now - _day(reminders[-1]["date"])).days < policy["late_days"]:
            result.update(reason="本周期已提醒，等待更新", waiting=True)
            return
        level = "gentle" if last else "first"
        if len(reminders) >= policy["final_reminders"]:
            if reminders[-1].get("reminder_level") == "final":
                result.update(reason="最终通知后仍无更新，请讨论后续处理", quiet=False, recommendation="")
                return
            level = "final"
        elif reminders and gap // 7 + 1 >= policy["strong_cycles"]:
            level = "strong"
        result.update(quiet=False, needs_reply=True, recommendation="提醒更新", reminder_level=level,
                      reason=("未按期恢复更新" if last else "尚未收到首次更新") + f" · 约定日 {next_due}")
        return
    if not last:
        result["reason"] = "等待首次更新"
        return
    previous = next((e for e in reversed(valid) if e.get("decision") == "肯定与鼓励"), None)
    if (gap < 0 and all(i in cycles and schedule.on_time(cycles[i], i)
                        for i in range(current, current - policy["encourage_cycles"], -1)) and
            (not previous or (previous["floor"] < last["floor"] and
                              (now - _day(previous["date"])).days >= 7 * policy["encourage_cooldown"]))):
        result.update(quiet=False, needs_reply=True, recommendation="肯定与鼓励", reason="已连续按期更新",
                      request_floor=str(last["floor"]), request_summary=last["summary"],
                      request_hash=last["digest"], request_updated_at=last["updated"])


def _review(events, result, receipts=None, *, question_marks=None):
    """Show the evidence and track requests only within the approved project."""
    evidence, agreed, relevant = [], [], []
    approval_floor = max((e["floor"] for e in events if e.get("approval")), default=1)
    for event in events:
        floor = event["floor"]
        if floor < approval_floor and floor != 1:
            continue
        if event.get("materials"):
            source = ("原提案，须核对最终约定" if floor == 1 else "申请人提交，待核验" if event.get("applicant")
                      else "委员会范围调整，待核对" if event.get("scope") else "委员会立项通知")
            target = evidence if event.get("applicant") else agreed
            target.extend(f"#{floor} {source} · {v}" for v in event["materials"])
        if floor > approval_floor:
            relevant.append(_legacy_event(event))
    result["evidence"] = "\n".join(agreed[-8:] + evidence[:4] + evidence[4:][-12:])
    review_requests.project(relevant, result, receipts or {}, question_marks=question_marks)


def evaluate(source, policy, *, now, publications=(), receipts=None, question_marks=None):
    """Evaluate only as of a successful fetch. No reminder based on stale cache."""
    result = dict(scene="progress", suggested_scene="progress", reason="本周无需主动回复",
                  recommendation="暂无沟通", reminder_level="", request_floor="", request_summary="",
                  request_hash="", request_updated_at="", checklist="", follow_up="", requests=[],
                  needs_reply=False, waiting=False, quiet=True, warning="", evidence="")
    lookup = {e["floor"]: e for e in source.get("events", [])}
    for notice in publications:
        floor = notice["floor"]
        lookup[floor] = {**lookup.get(floor, {}), **notice}
    events = [lookup[n] for n in sorted(lookup)]
    tracking = source.get("tracking", {})
    if source.get("incomplete") or any(not e.get("date") for e in events if e.get("progress")):
        result.update(warning="论坛记录不完整，请核对更新和申请", quiet=False, recommendation="")
    else:
        _timing(events, tracking, policy, now, result, source.get("observed_at"))
    if result["quiet"] and result["reason"] == "本周无需主动回复":
        week = now - timedelta(days=(now.weekday() - 2) % 7)
        ordinary = next((e for e in reversed(events) if e.get("report_kind") == "report"
                         and str(week) <= e["date"] <= str(now)), None)
        if ordinary:
            result.update(reason="普通进展，未申请评审或拨款", request_floor=str(ordinary["floor"]),
                          request_summary=ordinary["summary"], request_hash=ordinary["digest"],
                          request_updated_at=ordinary["updated"])
    _review(events, result, None if source.get("incomplete") else receipts, question_marks=question_marks)
    for key, label in (("acceptance_criteria", "验收约定"), ("repository_url", "仓库"), ("demo_url", "演示")):
        if tracking.get(key):
            result["evidence"] = (result["evidence"] + f"\n{label} · {str(tracking[key])[:420]}").strip()
    return result


def _history(conn, topic, week):
    """Linked published resolutions take precedence over language heuristics."""
    for floor, stamp, basis in conn.execute(
            """SELECT published_floor,published_at,basis_json FROM review_drafts
               WHERE topic_id=? AND published_floor IS NOT NULL AND reply_week<=?""", (topic, week)):
        try:
            document = json.loads(basis or "{}")
        except ValueError:
            continue
        row = document.get("resolution") if isinstance(document, dict) else None
        if not isinstance(row, dict) or not row.get("decision"):
            continue
        target = str(row.get("request_floor") or "")
        if target and (not re.fullmatch(r"[1-9][0-9]{0,8}", target) or int(target) >= floor):
            continue
        fields = {k: row[k] for k in ("decision", "funding_action", "reply_matter", "request_hash", "review_scene", "request_summary",
                                      "follow_up", "reminder_level") if isinstance(row.get(k), str)}
        if row.get("decision") == "待补充说明":
            from .committee_writing import public_text
            fields["public_note"] = public_text(str(row.get("note", "")))
        yield dict(floor=floor, date=str(_day(stamp) or ""), published_at=stamp, request_floor=target, **fields)


def _context(text):
    if language.retest(text):
        return {"retest": True}
    subject = language.subject(text)
    return {"subject": subject} if subject else {}


def _has_review(conn, topic, source, floor, kind):
    """Do not move an existing ballot by changing the classifier at read time."""
    # With two open requests an untargeted decision cannot settle either.
    # Removing one candidate could otherwise silently redirect that decision.
    if any(e["floor"] > floor and e.get("decision") in review_requests._DECISIONS
           and not (e.get("request_floor") or e.get("reply_to")) for e in source["events"]):
        return True
    week = source.get("week")
    if not week:
        return False
    from . import agenda_rounds, review_matters
    if conn.execute("""SELECT 1 FROM review_drafts WHERE topic_id=?
                       AND (reply_week=? OR published_floor>?) LIMIT 1""", (topic, week, floor)).fetchone():
        return True
    info = agenda_rounds.read(conn, topic, week)
    targets = info.get("execution_targets", {})
    if any(not targets.get(actor) or str(targets[actor]) == str(floor)
           for actor in info.get("execution_ballots", {})):
        return True
    saved = _read(conn, review_matters.PREFIX + f"{week}:{topic}")
    return f"{floor}/{kind}" in saved.get("subjects", {})


def _reassess(conn, topic, source):
    """Project older evidence at read time. Never rewrite history or infer from a snippet alone."""
    events = source.get("events", [])
    legacy = any(e.get("intent_version") in (1, 2) for e in events)
    if source.get("incomplete"):
        return source
    v4 = any(e.get("intent_version") == 4 for e in events)
    if v4:
        # Only a complete matching body may justify a new association.
        from . import forum_intake
        archive = forum_intake.read(conn, topic)
        posts = archive.get("posts", {})
        materials = archive.get("review", {}).get("materials", {})

        def upgrade(event):
            if not event.get("applicant") or event.get("intent_version") != 4:
                return event
            key = str(event["floor"])
            digest = event.get("digest")
            text = event.get("summary", "")
            if text and request_digest(text) == digest:
                return _amendment(event, text)
            post = posts.get(key, {})
            text = post.get("text")
            if text and not post.get("restricted") and materials.get(key) == digest == request_digest(text):
                return _amendment(event, text)
            return event

        events = [upgrade(e) for e in events]
        source = dict(source, events=events)
    if not (legacy or v4 or any(
            e.get("intent_version") == 3 and e.get("flags") in (["question"], ["payment"]) for e in events)):
        return source
    thread = _read(conn, "mcp_thread:" + str(topic))
    observed = _day(source.get("observed"))
    if (not observed or thread.get("complete") is not True or thread.get("source") != "agenda"
            or str(thread.get("topic_id")) != str(topic) or _day(thread.get("as_of")) != observed):
        return source
    posts = {}
    for p in thread.get("posts") or []:
        if not isinstance(p, dict) or type(p.get("floor")) is not int or p["floor"] in posts:
            return source
        posts[p["floor"]] = p

    def enrich(e):
        p = posts.get(e["floor"], {})
        text = p.get("text")
        if not isinstance(text, str) or not text or p.get("truncated") or p.get("partial"):
            return e
        if not e.get("applicant"):
            if (legacy and p.get("role") == "committee" and e.get("reply_to") and p.get("at")
                    and p["at"] == e.get("posted_at") and (answer := language.answer(text))
                    and any(request_digest(user.lower() + " " + text) == e.get("notice_digest")
                            for user in project_tracking.COMMITTEE_USERS)):
                return dict(e, topic_answer=answer)
            return e
        if (p.get("role") != "applicant" or not e.get("updated")
                or e["updated"] != (p.get("updated_at") or p.get("at"))):
            return e
        version = e.get("intent_version")
        if version == 4 and request_digest(text) == e.get("digest"):
            return _amendment(e, text)
        if version == 3 and (e.get("flags") == ["question"] or (
                e.get("flags") == ["payment"] and _PAST_REQUEST.search(text))):
            # Demand the full original, no existing review against this floor,
            # and no remaining ask. Never clear one part of a mixed request.
            if (request_digest(text) == e.get("digest") and not _intent(text)[0]
                    and not _has_review(conn, topic, source, e["floor"], e["flags"][0])):
                revised = dict(e, flags=[], summary=" ".join(text.split())[:230])
                revised.pop("part", None)
                return revised
        # A truncated v2 excerpt cannot establish a requested amount. Re-read
        # only the matching full post, without changing votes or saved evidence.
        if (version in (1, 2) and request_digest(text) == e.get("digest")
                and set(e.get("flags") or ()) & {"review", "payment"}):
            parts = []
            flags, summary = _intent(text, payment_parts=parts)
            if "payment" in flags:
                return dict(e, flags=sorted(set(e.get("flags") or []) | set(flags)),
                            summary=summary, part=parts[0] if len(parts) == 1 else "")
        if version != 1 or e.get("flags") not in ([], ["question"]):
            return e
        summary = e.get("summary")
        compact = " ".join(text.split())
        if not summary or summary not in compact:
            return e
        if e["flags"] and summary not in " ".join(language.prose(text).split()) and not _intent(text)[0]:
            # Rendering can omit code and link targets. Require an exact matching
            # excerpt in context and no other actionable question before dropping it.
            return dict(e, flags=[], summary=compact[:230], supplement=True)
        if request_digest(text) == e.get("digest"):
            if e["flags"]:
                return dict(e, **_context(text))
            if language.retest(text) and _intent(text)[0] == ["question"]:
                return dict(e, flags=["question"], retest=True)
        return e

    return dict(source, events=[enrich(e) for e in events])


def _current(conn, topic, week, source, meetings):
    from .execution_funds import confirmed_records
    from . import review_questions
    if source.get("week") == week:
        source = _reassess(conn, topic, source)
    publications = list(_history(conn, topic, week))
    receipts = review_requests.payments(conn, topic, source, meetings)
    result = evaluate(source, settings(conn, topic), now=_day(source["observed"]),
                      publications=publications, receipts=receipts,
                      question_marks=_read(conn, review_questions.PREFIX + str(topic)))
    if result["requests"]:
        # Reuse the previously confirmed verification basis. A saved resolution
        # alone cannot stand in for actually asking the applicant for materials.
        confirmed = confirmed_records(conn, topic, meetings)
        for (when, _), previous in sorted(confirmed.items(), reverse=True):
            if when >= week or previous.get("request_floor") != result["request_floor"]:
                continue
            if previous.get("request_hash") and previous["request_hash"] != result["request_hash"]:
                continue
            result.update(checklist=previous.get("checklist", ""), prior_decision=previous.get("decision", ""),
                          prior_week=when)
            if not result["waiting"] and previous.get("decision") not in ("待定论", "暂无沟通"):
                result["warning"] = " · ".join(filter(None, [result["warning"], "上周已有决议，请核对原草稿及发布情况"]))
            break
    return result


def describe(conn, topic, week, *, meetings=None):
    topic = str(topic)
    source = _read(conn, "execution_history:" + topic)
    if not source:
        return {}
    if source["week"] > week:
        from . import review_reconcile
        pair = review_reconcile.links(conn).get((week, topic))
        if pair and pair["owner"] == week and pair.get("mode") == "late_round":
            return pair["late_signal"]
        return _read(conn, f"execution_snapshot:{topic}:{week}")
    if source["week"] < week:
        source["incomplete"] = True
    return _current(conn, topic, week, source, meetings)


def capture(conn, week, refreshed, *, cards=None, observations=None):
    """Retain quiet projects in the meeting, without reopening finished work."""
    from . import legacy, review_impact
    if observations is None:
        observations = legacy.execution_snapshot(refreshed)
    if not observations:
        return
    meetings = legacy.decision_meetings(conn)
    active = []
    visible = {str(r.get("post_id")): r for r in refreshed["items"].get("in_progress", [])}
    for topic, (card, observation) in observations.items():
        key = "execution_history:" + topic
        previous = _read(conn, key)
        if previous and previous["week"] > week:
            continue
        source = dict(observation, week=week)
        if previous and source["incomplete"]:
            # An incomplete stream must not erase an earlier missed request.
            events = {e["floor"]: e for e in previous["events"]}
            events.update({e["floor"]: e for e in source["events"]})
            source["events"] = list(events.values())
        summary = _current(conn, topic, week, source, meetings)
        if cards is not None and topic in cards and cards[topic].get("bucket") == "in_progress":
            # Keep every substantive applicant floor in the comparison, including
            # links on older request floors. A courtesy may advance latest_op_floor
            # without changing the evidence on which members actually voted.
            if source["incomplete"]:
                cards[topic].update(latest_op_floor=0, body_hash="", latest_hash="")
            else:
                cards[topic].update(execution_materials={
                    str(e["floor"]): e["digest"] for e in source["events"]
                    if e.get("applicant") and not e.get("courtesy")},
                    execution_impact=review_impact.overview(source["events"]),
                    execution_terminal=bool(summary.get("terminal")))
        if source != previous:
            _save(conn, key, source)
        summary_key = f"execution_snapshot:{topic}:{week}"
        if summary != _read(conn, summary_key):
            _save(conn, summary_key, summary)
        if not summary.get("terminal"):
            # legacy retained a verified card only for the same week and stage.
            # Keep that display copy separate from the incomplete observation.
            saved = visible.get(topic) or {}
            if source["incomplete"]:
                card = dict(saved if saved.get("stale") else card, stale=True)
            active.append(dict(card, execution=summary, ai_summary=saved.get("ai_summary") or "",
                               overdue_7d=not source["incomplete"] and summary["recommendation"] == "提醒更新"))
    active.sort(key=lambda x: x.get("last_op_time") or "")
    refreshed["items"]["in_progress"] = active
