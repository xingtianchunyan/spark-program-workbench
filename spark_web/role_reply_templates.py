"""Public reply precedents organized by the actual posting account."""

from __future__ import annotations

import json
from pathlib import Path

from . import drafting_characters, draft_templates


AUTO_TEMPLATE = "__role_auto__"
_LIBRARY_PATH = Path(__file__).with_name("personas") / "reply_templates.json"

# Conditions that the example alone cannot convey.
_SCENARIO_RULES = {
    "application": ("使用示例的立项句式前，先确认本轮对象是提案立项。只有正式记录才能写批准、待定标签或拒绝。"
                    "条件、预算、复审及邀约分别核对，有记录才写。"),
    "milestone": ("保留验收期次、核对入口、核验结果和具体补证。只有核验记录支持时才用第一人称表示已运行或已验证。"),
    "funding": ("区分拨款申请获批、暂缓及实际发放。分期比例、金额、币种、触发条件与申请人待办只用已确认的信息。"),
    "payment": ("期次、实际金额和本次交易凭据进入固定打款通知。只有已执行的付款可用此模板。"),
    "change": ("写清旧范围或旧日期与已批准的调整值。提交确认、换算或补充验收标准只在本轮已有安排时写。"),
    "progress": ("引用实际发生的更新或有记录的延迟。仅在确有待核项时提出具体问题，省略推测的期限和后果。"),
    "completion": ("区分单项验收、仍在结项评审与正式结项。尾款、归档和维护分别核对，省略未决定的安排。"),
    "closure": ("终止项目、停止后续资助、关闭论坛帖子是独立事项。分别说明已确定的范围、理由与善后，未确定的省略。"),
    "process": ("只写实际流程、渠道及可执行下一步。未定的时间不得写成承诺，已确认的偏好不重复询问。"),
    "technical": ("区分申请人的假设和已核实的边界；聚焦具体用户路径或可复现入口，不推定尚未实测的结果。"),
    "pre_review": ("用个人预审口吻，只保留能影响本轮判断的具体问题。可选验证入口只在有帮助时提出。"),
}


def library(*, include_archived=False) -> dict:
    templates = {}
    for case in json.loads(_LIBRARY_PATH.read_text(encoding="utf-8")):
        key = f"角色 · {case['author']} · {case['title']}"
        kind = case.get("kind", "reply")
        if kind == "pre_review" and not include_archived:
            continue
        language = case.get("language", "en")
        sections = dict(case["sections"])
        if draft_templates.proposal_rejection_template(key, case):
            sections["decision"] = sections.get("decision", "") + "\n\n" + draft_templates.PROPOSAL_REJECTION_RULE
        if case["matter"] == "application" and case["outcomes"] == ["deferred"]:
            sections = {"decision": draft_templates.PROPOSAL_PENDING_RULE,
                        "reasons": draft_templates.PROPOSAL_PENDING_BODY}
        rule = _SCENARIO_RULES[case["matter"]]
        example = f"可借用句式，按本次材料替换方括号字段；前提不成立时省去对应句。\n{case['example']}"
        sections["format"] = "\n\n".join(filter(None, (sections.get("format"), rule, example)))
        if kind != "report":
            signer = drafting_characters.identity(case["author"])
            reference = draft_templates.LIAISON_SIGNATURE if case.get("committee") else ""
            sections["closing"] = drafting_characters.reply_signature(signer, language, reference, kind)
        templates[key] = {
            "desc": case["description"], "template": case["example"], "source_text": case["example"],
            "structure": {"kind": kind, "opening": language, "knowledge": "auto",
                          "ending_language": language, "sections": sections},
            "role_template": {field: case[field] for field in ("author", "title", "matter", "outcomes", "sources")},
        }
    return templates


def match(templates: dict, author: str, basis: dict, kind: str = "reply", *, payment_record=False) -> str:
    subjects = basis["request"]["ids"]
    outcome = basis["conclusion"]["id"]
    if len(subjects) != 1 or subjects[0] == "unknown":
        return ""
    if (subjects[0] == "application" and basis["request"].get("floor")
            and basis["project_stage"]["id"] in {"in_progress", "completion", "closure"}):
        return ""
    for key, template in templates.items():
        case = template.get("role_template")
        if (case and case["matter"] != "pre_review"
                and case["author"] == author and template["structure"]["kind"] == kind
                and (case["matter"] != "payment" or payment_record)
                and subjects[0] == case["matter"] and outcome in case["outcomes"]):
            return key
    return ""
