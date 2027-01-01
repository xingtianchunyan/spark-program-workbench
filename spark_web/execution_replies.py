"""Render only facts from an explicit execution resolution, independently of persona."""
import re
from decimal import Decimal, localcontext

from . import completion_prose
from .execution_decisions import COMBINED, FUNDING, INTERIM, valid_funding
from .execution_scenes import SETTLEMENT

COMPLETIONS = frozenset(SETTLEMENT)
CLOSURES = frozenset(("关停项目", "关停并部分拨款", "关停且不再拨款"))


def review_outcome(decision):
    if decision in COMPLETIONS:
        return "completed"
    if decision in CLOSURES:
        return "closed"
    if decision in ("待补充说明", INTERIM):
        return "deferred"
    return "approved" if decision == "通过评审" else "follow_up"


# Template sections stay editable. The decision itself belongs to the minutes.
TEMPLATES = {
    "进展 · 首次更新提醒": (
        "请申请人发布首次进展。仅限立项后尚无实质更新的项目。",
        "如有约定，询问启动情况、目前已完成的工作和阻碍。",
        "请在本帖简短更新，不推断项目已经停滞，不自行设定期限。"),
    "里程碑 · 待补材料": (
        "本次审核仍待说明，项目继续执行。",
        "先说实际操作到哪一步、哪里卡住，再问本轮需要的证据和核验方式。",
        "说明需要提供的材料与核验方式，不先行判定通过或失败。"),
    "结项 · 部分验收": (
        "确认委员会按已完成部分准予结项，说明本次批准的最终款项。",
        "只写已核定的补正要求。补正不影响已作出的结项与拨款决定。",
        "未完成的部分不再要求继续交付，未获批准的余额不再拨付。"),
    "关停 · 酌情拨款": (
        "说明未通过验收，项目关停，委员会酌情批准一次最终拨款。",
        "根据约定与交付差距说明原因，只认可已经核实的部分工作。",
        "保留已批准事项，不承诺付款日期，不推定结项、退款或锁帖。"),
    "关停 · 不再拨款": (
        "说明未通过验收，项目关停，不再批准新款项。",
        "以约定的交付目标和已确认的验收结果解释原因。",
        "不要求继续交付，不推测已付款项的处理方式。"),
    "里程碑 · 通过评审": (
        "确认本次通过验收的交付。不自动同意拨款或结项。",
        "只写已核实的成果和验证依据，不虚构亲自运行或测试的经历。",
        "后续要求以本次记录为准，不为已通过的内容另设验收条件。"),
    "里程碑 · 未通过评审": (
        "本次里程碑尚未通过，项目继续进行。",
        "说明具体差距及对应的验收要求，区分缺少证据和实际未达标。",
        "明确已要求补充的材料、复核方式，不推断拒绝资助或项目关停。"),
    "拨款 · 同意": (
        "确认批准本次拨款，不推断已付款、已通过里程碑或已结项。",
        "只采用本轮批准的比例或美元金额，不自行按总预算推算。",
        "不承诺付款日期，不要求确认收款。"),
    "拨款 · 暂缓": (
        "本期拨款暂缓，仍可复核。",
        "说明暂缓的实际原因，指出仍待核对的证据。",
        "写出已确认的复核前提，不承诺批准、付款或报销。"),
    "拨款 · 本期不批准": (
        "仅传达本次资金申请未获批准。",
        "说明与本期申请直接相关的理由，不扩大到项目整体。",
        "有明确安排才说明后续步骤，不自行邀请重新申请。"),
    "结项 · 待补材料": (
        "结项审核尚缺材料，不宣布已经结项。",
        "回应已经尝试的步骤，只问仍无法核实的最终交付及所需证据。",
        "列出所需补件及提交方式，不自行安排尾款或承诺完成日期。"),
    "结项 · 确认完成": (
        "简短确认项目获准结项。",
        "仅说明批准结项和已确认的尾款安排，不预告另发报告。",
        "不得推定已支付尾款。"),
    "关闭 · 简短通知": (
        "明确停止的是本期资助、项目还是论坛讨论，分别限定范围。",
        "简述本轮确认的事实和理由，不推测过错。",
        "退款、锁帖、停止开发等后续安排须各有明确决定。"),
    "进展 · 日常回应": (
        "回应申请人本次更新或问题。",
        "有直接问题先回答。仅需鼓励时，点出一项已核实的具体进展即可。",
        "只追问本轮明确要核对的事项，不催更，不宣布验收或资金结论。"),
}


def _amount(raw):
    if not valid_funding(raw):
        raise ValueError("请核对本期批准拨款的金额或比例")
    value = raw.strip().replace("％", "%")
    number = re.search(r"[0-9]+(?:\.[0-9]+)?", value)[0]
    return number + ("%" if value.endswith("%") else " USD")


def _number(value):
    result = format(Decimal(value), ",f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def _paid_amount(options, receipt, zh, *, short=False):
    amount = _number(receipt["amount"]) + " CKB"
    percent = receipt.get("percent")
    if short and not percent:
        # Older records may have only a verified CKB figure. Never invent a
        # contractual percentage or round a partial payment up to 100%.
        with localcontext() as ctx:
            ctx.prec = 64
            rate = Decimal(receipt["amount"]) * 100 / Decimal(options["grant_ckb"])
            rounded = rate.quantize(Decimal("0.01"))
            if 0 < rounded < 100:
                percent = format(rounded.normalize(), "f") + "%"
    if percent:
        with localcontext() as ctx:
            ctx.prec = 64
            exact = Decimal(options["grant_ckb"]) * Decimal(percent[:-1]) == Decimal(receipt["amount"]) * 100
        if zh:
            amount += f"（{'占' if exact else '约占'}立项总额的 {percent}）"
        else:
            amount += f" ({'' if exact else 'approximately '}{percent} of the total grant)"
    return amount


def completion_notice(project, amount, tx_hash="", *, partial=False, zh=False, pending="", correction=False):
    """Fixed short notice and template preview. A verified transaction gates receipt wording."""
    if zh:
        if partial:
            result = (f"委员会已完成最终评审，同意按已验收的部分为{project or '该项目'}结项。"
                      "未完成的部分无需继续交付，未获批准的剩余资助不再发放。")
        else:
            result = f"委员会已完成最终评审，恭喜{project or '项目'}顺利结项！"
    elif partial:
        result = ("The committee has completed its final review. "
                  f"We have approved the completion of {project or 'the project'} based on the accepted portion of the work. "
                  "No further development is required. The unapproved balance of the grant will not be disbursed.")
    else:
        result = ("The committee has completed its final review. "
                  f"Congratulations on the successful completion of {project or 'your project'}!")
    if partial and correction:
        result = (f"委员会已同意按已验收的部分为{project or '该项目'}结项。无需继续开发，未获批准的余额不再发放。请在结项后补正报告。" if zh else
                  f"We have approved the completion of {project or 'the project'} for the accepted work. "
                  "No further development is required. The unapproved balance will not be disbursed. "
                  "Please submit the report corrections after closure.")
    paragraphs = [result]
    if tx_hash:
        paragraphs.append(f"尾款 {amount} 已发放。" if zh else f"The final installment of {amount} has been disbursed.")
    elif amount:
        paragraphs.append(f"委员会已批准尾款 {amount}。" if zh else f"The committee has approved a final payment of {amount}.")
    elif not pending:
        paragraphs.append("无剩余尾款。" if zh else "No grant balance remains outstanding.")
    if pending:
        paragraphs.append(f"此前已批准的 {pending} 仍待支付。" if zh else
                          f"A previously approved amount of {pending} remains outstanding.")
    if tx_hash:
        link = f"[{tx_hash}](https://explorer.nervos.org/en/transaction/{tx_hash})"
        paragraphs.extend([f"交易哈希：{link}。" if zh else f"Transaction hash: {link}.",
                           "请确认收款。" if zh else "Please confirm receipt."])
    return "\n\n".join(paragraphs)


def settlement_balance(options, receipt=None, *, zh=False):
    """Both layouts draw their financial paragraph from the same frozen record."""
    usd, ckb, paid, reserved = (_number(options[key]) for key in
                                ("grant_usd", "grant_ckb", "paid_ckb", "reserved_ckb"))
    lines = ([f"立项资助总额为 {usd} USD，锁定为 {ckb} CKB。", f"本轮评审前已发放 {paid} CKB。"] if zh else
             [f"The original grant of {usd} USD was fixed at {ckb} CKB.",
              f"Disbursements before this review totaled {paid} CKB."])
    if Decimal(options["reserved_ckb"]):
        lines.append(f"此前已批准的 {reserved} CKB 仍待支付。" if zh else
                     f"A previously approved amount of {reserved} CKB remains outstanding.")
    if receipt:
        amount = _paid_amount(options, receipt, zh)
        url = "https://explorer.nervos.org/en/transaction/" + receipt["tx_hash"]
        lines.append(f"尾款 {amount} 已发放。[查看交易]({url})" if zh else
                     f"The final payment of {amount} has been disbursed. [View transaction]({url})")
    elif Decimal(options["payout_ckb"]):
        payout = _number(options["payout_ckb"])
        lines.append(f"本轮批准尾款 {payout} CKB。" if zh else
                     f"The committee approved a final payment of {payout} CKB in this review.")
    else:
        lines.append("此前批准的款项已覆盖全部资助额。" if zh else
                     "The entire grant was already covered by earlier approvals.")
    if options.get("settlement_basis"):
        from .execution_funds import _balances, _ckb, _totals, _units
        total = _totals(options)[1]
        units = sum(_balances(options)) + _units(options["payout_ckb"], "本次批准")
        accepted, balance = _number(_ckb(units)), _number(_ckb(total - units))
        lines.append(f"累计批准 {accepted} CKB。剩余 {balance} CKB 不再发放。" if zh else
                     f"Cumulative funding approved is {accepted} CKB. "
                     f"The remaining {balance} CKB will not be disbursed.")
    return ("" if zh else " ").join(lines)


def _review_decision(row, options, zh, receipt=None, project=""):
    """Render one immutable outcome from the approved record. No exchange-rate lookup."""
    decision = row["decision"]
    action, scene = options["funding_action"], options["review_scene"]
    if decision == "通过评审":
        name = options.get("milestone_id") or ("本次里程碑" if zh else "this milestone")
        outcome = (f"委员会已通过{name}的交付评审。" if zh else
                   f"The committee has accepted the deliverables for {name}.")
    elif decision == "待补充说明":
        name = ("结项评审" if zh else "final review") if scene == "final" else (
            (options.get("milestone_id") or "里程碑") + "评审" if zh else
            (options.get("milestone_id") or "milestone") + " review")
        return (f"委员会需要进一步说明才能完成{name}。" if zh else
                f"The committee needs clarification before it can complete the {name}.")
    elif decision == "通过并结项":
        outcome = ("委员会同意项目结项。" if zh else
                   "The committee has approved the project’s completion.")
    elif decision == "部分通过并结项":
        outcome = ("委员会同意按已验收的部分结项。" if zh else
                   "Based on the accepted portion of the work, the committee has approved the project’s completion.")
    elif decision == "关停项目":
        outcome = "委员会决定关停该项目。" if zh else "The committee has decided to terminate the project."
    elif decision in CLOSURES:
        scope = ("最终" if zh else "final") if scene == "final" else (
            options.get("milestone_id") or ("本期" if zh else "milestone"))
        outcome = (f"{scope}交付未达到约定的验收标准，委员会决定关停该项目。" if zh else
                   f"The {scope} deliverables did not meet the agreed acceptance criteria. "
                   "The committee has decided to terminate the project.")
    else:
        return ""
    correction = completion_prose.correction_required(row)
    condition = completion_prose.release_condition(row, zh=zh)
    if condition and (receipt or not Decimal(options["payout_ckb"])):
        raise ValueError("尾款发放条件与实付记录或可付余额不符，请复核后再起草。")
    if options.get("notice_format") == "report" and decision in COMPLETIONS:
        # The report's Budget Utilization section includes the full financial breakdown.
        if decision == "部分通过并结项":
            if correction:
                return outcome + ("无需继续开发，请在结项后补正报告，未获批准的余额不再拨付。" if zh else
                                  " No further development is required. Please correct the report after closure. "
                                  "The unapproved balance will not be awarded.")
            return (outcome + "未完成部分无需继续交付，未获批准的余额不再拨付。" if zh else
                    outcome + " No further development is required. The unapproved balance will not be awarded.")
        return "\n\n".join(filter(None, (outcome, condition)))
    amount = ""
    if action in ("all", "approve") and Decimal(options["payout_ckb"]):
        amount = _number(options["payout_ckb"]) + " CKB"
        if action == "approve":
            term = _amount(row["budget"])
            if term.endswith("%"):
                term = ("总资助额的 " + term if zh else term + " of the total grant")
            amount += f"（{term}）" if zh else f" ({term})"
    if decision in COMPLETIONS:
        pending = Decimal(options.get("reserved_ckb") or "0")
        if receipt:
            amount = _paid_amount(options, receipt, zh, short=True)
        notice = completion_notice(project, amount, receipt["tx_hash"] if receipt else "",
                                   partial=decision == "部分通过并结项", zh=zh,
                                   correction=correction,
                                   pending=_number(pending) + " CKB" if pending else "")
        return "\n\n".join(filter(None, (notice, condition)))
    sentences = [outcome]
    if amount:
        if decision in CLOSURES:
            sentences.append(f"委员会酌情批准最后一笔拨款 {amount}。" if zh else
                             f"The committee has approved a final discretionary payment of {amount}.")
        else:
            sentences[0] = (outcome[:-1] + f"，并批准拨款 {amount}。" if zh else
                            outcome[:-1] + f" and approved an installment of {amount}.")
    if decision in CLOSURES:
        sentences.append("不再批准其他拨款。" if zh else "No further funding will be approved.")
    return ("" if zh else " ").join(sentences)


def fixed_decision(resolution, options, language, receipt=None, *, project=""):
    """No amount, scope or milestone can come from the free-text note."""
    decision = resolution["decision"]
    zh = language == "zh"
    if options.get("review_scene"):
        return _review_decision(resolution, options, zh, receipt, project)
    matter = options.get("reply_matter")
    action = options.get("funding_action")
    sentences = []
    if decision in ("通过评审", COMBINED, "未通过评审") and matter not in ("funding", "completion"):
        ref = options.get("milestone_id")
        name = ("里程碑 " + ref if ref else "本次里程碑") if zh else (ref or "this milestone")
        if decision == "未通过评审":
            sentences.append(f"{name} 的交付内容尚未通过委员会评审。" if zh else
                             f"The submitted work does not yet meet the acceptance criteria for {name}.")
        else:
            sentences.append(f"{name} 的交付内容已通过委员会评审。" if zh else
                             f"The committee has approved the deliverables for {name}.")
    elif decision == "未通过评审" and matter == "completion":
        sentences.append("委员会仍需补充材料才能完成结项评审。" if zh else
                         "The committee needs additional evidence to complete its final review.")
    elif decision == "完成":
        sentences.append("委员会已完成最终评审，同意项目结项。" if zh else
                         "The committee has completed its final review and approved the project’s completion.")
    elif decision == "关闭":
        scope = options.get("closure_scope")
        sentences.append({
            "funding": ("委员会决定终止对该项目的资助。", "The committee has decided to discontinue funding for this project."),
            "project": ("委员会决定关闭该项目。", "The committee has decided to close this project."),
            # A legacy closure may identify neither the project nor its funding.
            None: ("委员会已就本事项作出关闭决定。", "The committee has decided to close this matter."),
        }[scope or None][0 if zh else 1])

    if decision in FUNDING:
        amount = _amount(resolution["budget"])
        if zh:
            sentences.append(f"委员会已批准本期拨款 {amount}。")
        elif amount.endswith("%"):
            sentences.append(f"The committee has approved the {amount} installment.")
        else:
            sentences.append(f"The committee has approved a disbursement of {amount}.")
    elif action == "defer":
        sentences.append("委员会决定暂缓审批本期拨款申请。" if zh else
                         "The committee has deferred its decision on this installment request.")
    elif action == "decline":
        sentences.append("委员会未批准本期拨款申请。" if zh else
                         "The committee has declined this installment request.")
    return ("" if zh else " ").join(sentences)


def reply_instructions(situation, fixed, *, language="en"):
    options = situation["reply_options"]
    parts = []
    if fixed:
        parts.append("工作台将自动写入以下决定，正文中不要复述、改写或另作决定。\n" + fixed)
        if requires_explanation(situation):
            parts.append("必须保留已记录的具体理由、补充材料或核验结果。有冲突时标注 [[review]]。")
        else:
            parts.append("只写可公开的理由、证据和已确定的后续安排。无此类材料时只输出 [[decision_only]]。")
    if options.get("review_scene"):
        parts.append("工作台负责正式验收结论、项目去向和全部金额。正文只整理与本次申请直接相关的公开意见。"
                     "不得声称已付款，不另行换算或写入任何拨款金额、比例、承诺、退款或付款日期。"
                     "拨款比例仅表示立项通知锁定总额中的占比。")
        decision = situation["recorded_decision"]
        if decision == "通过评审":
            parts.append("严格区分本期已通过的工作和下一期要求，不把后续要求当作本期条件。")
        elif decision == "待补充说明":
            parts.append("评审尚未结束。具体列出需说明的问题、材料和已确认的核验方式，不宣告成败。")
        elif decision in CLOSURES:
            parts.append("仅说明关停依据，不视为部分通过或结项，不推定退款、锁帖或重新申请。")
        elif decision in COMPLETIONS and options.get("notice_format") == "report":
            parts.append(("中文正文配中英双语章节标题。" if language == "zh" else "使用英文撰写正式公开结项报告。")
                         + "工作台插入标题、资金明细和正式决议。只写其余章节，区分申请人自述和已核验结果。")
            if decision == "部分通过并结项":
                parts.append("清晰区分已验收和未完成的范围。已准予结项，无需继续交付未完成部分。")
                parts.append("只在决议明确要求时写结项后的报告补正，不能把建议当要求，不能把补正写成结项或支付的前置条件。")
        elif decision == "提醒更新":
            parts.append({"first": "这是首次更新提醒，不提恢复更新、再次催促或关停。",
                          "gentle": "请恢复进展更新，不发出警告。", "strong": "沿用有记录的联系事实，明确询问当前进展。",
                          "final": "只有明确确认的期限和后果才可写入最终通知。"}[options["reminder_level"]])
        elif decision == "肯定与鼓励":
            parts.append("用一两句肯定申请人实际完成的具体进展，不催更或引入验收要求。")
    elif options.get("funding_action") in ("defer", "decline"):
        key = "拨款 · 暂缓" if options["funding_action"] == "defer" else "拨款 · 本期不批准"
        parts.append(" ".join(TEMPLATES[key][1:]))
    return "\n".join(parts)


def requires_explanation(situation):
    options = situation.get("reply_options", {})
    if options.get("review_scene"):
        return (options.get("notice_format") == "report" or situation.get("recorded_decision") in
                CLOSURES | {"待补充说明", "肯定与鼓励", "回应问题", "提醒更新"})
    return (situation.get("recorded_decision") == "未通过评审"
            or options.get("funding_action") in ("defer", "decline")
            or options.get("notice_format") == "report")


def decision_summary(situation):
    """Use the resolved subject in public writing instructions and paragraph sources."""
    conclusion = situation["conclusion"]
    options = situation["reply_options"]
    detail = (options.get("milestone_id") if options.get("funding_action") == "approve"
              and not options.get("review_scene") else conclusion.get("detail"))
    parts = [conclusion["label"], detail]
    if options.get("closure_scope"):
        parts.append("项目" if options["closure_scope"] == "project" else "终止资助")
    if options.get("reminder_level"):
        parts.append({"first": "首次更新", "gentle": "普通提醒", "strong": "加强提醒", "final": "最终通知"}[options["reminder_level"]])
    return " · ".join(filter(None, parts))
