"""Render only facts from an explicit execution resolution, independently of persona."""
import re

from .execution_decisions import COMBINED, FUNDING, valid_funding


# Template sections stay editable. The decision itself belongs to the minutes.
TEMPLATES = {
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
        "写出已确认的复核条件，不承诺一定批准。"),
    "拨款 · 本期不批准": (
        "仅传达本次资金申请未获批准。",
        "说明与本期申请直接相关的理由，不扩大到项目整体。",
        "有明确安排才说明后续步骤，不自行邀请重新申请。"),
    "结项 · 待补材料": (
        "结项审核尚缺材料，不宣布已经结项。",
        "对照验收依据，写明当前无法核实的最终交付。",
        "列出所需补件及提交方式，不自行安排尾款或承诺完成日期。"),
    "结项 · 确认完成": (
        "简短确认项目获准结项。",
        "可简述已核实的交付表现，不展开公开报告。",
        "仅写确有记录的后续事项，不推定已支付尾款。"),
    "关闭 · 简短通知": (
        "仅通知本次确认的关闭范围。",
        "简述有依据的终止原因，不补写未经证实的过错。",
        "后续安排须有明确决定，不自行要求退款、锁帖或停止开发。"),
    "进展 · 日常回应": (
        "回应申请人本次更新或问题。",
        "结合本轮明确记录的具体进展、困难或疑问简短回应。",
        "只提出已确认的问题或建议，不催更，不宣布验收或资金结论。"),
}


def _amount(raw):
    if not valid_funding(raw):
        raise ValueError("请核对本期批准拨款的金额或比例")
    value = raw.strip().replace("％", "%")
    number = re.search(r"[0-9]+(?:\.[0-9]+)?", value)[0]
    return number + ("%" if value.endswith("%") else " USD")


def fixed_decision(resolution, options, language):
    """No amount, scope or milestone can come from the free-text note."""
    decision = resolution["decision"]
    zh = language == "zh"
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


def reply_instructions(situation, fixed):
    options = situation["reply_options"]
    parts = []
    if fixed:
        parts.append("工作台将自动写入以下决定，正文中不要复述、改写或另作决定。\n" + fixed)
        if requires_explanation(situation):
            parts.append("必须保留已记录的具体理由、补充材料或核验结果。有冲突时标注 [[review]]。")
        else:
            parts.append("只写可公开的理由、证据和已确定的后续安排。无此类材料时只输出 [[decision_only]]。")
    if options.get("funding_action") in ("defer", "decline"):
        key = "拨款 · 暂缓" if options["funding_action"] == "defer" else "拨款 · 本期不批准"
        parts.append(" ".join(TEMPLATES[key][1:]))
    return "\n".join(parts)


def requires_explanation(situation):
    options = situation.get("reply_options", {})
    return (situation.get("recorded_decision") == "未通过评审"
            or options.get("funding_action") in ("defer", "decline")
            or options.get("notice_format") == "report")


def decision_summary(situation):
    """Use the resolved subject in public writing instructions and paragraph sources."""
    conclusion = situation["conclusion"]
    options = situation["reply_options"]
    detail = (options.get("milestone_id") if options.get("funding_action") == "approve" else conclusion.get("detail"))
    parts = [conclusion["label"], detail]
    if options.get("closure_scope"):
        parts.append("项目" if options["closure_scope"] == "project" else "终止资助")
    if options.get("reminder_level"):
        parts.append({"gentle": "普通提醒", "strong": "加强提醒", "final": "最终通知"}[options["reminder_level"]])
    return " · ".join(filter(None, parts))
