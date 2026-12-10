"""Deterministic meeting-to-draft planning; no AI, database writes or publishing."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Callable

from .draft_templates import latest_applicant_reply, reply_history
from . import draft_situations, first_payment, role_reply_templates


SIMPLE_TEMPLATE = "简洁决议通知"
DECISION_TEMPLATES = {
    "通过": "Approved (通过通知)",
    "待定": "Pending (打回待完善)",
    "拒绝": "Rejection (拒绝通知)",
    "关闭": "关停通知",
}
NO_REPLY = re.compile(r"本次无需回复|暂不回复|无需回复|no\s+reply\s+needed", re.I)
FOLLOW_UP = re.compile(r"简单催促|催更|提醒更新|催促|进度提醒|weekly\s+reminder|remind", re.I)
FINAL_REMINDER = re.compile(r"最后通牒|最后期限|最终期限|deadline", re.I)
PRESSURE_REMINDER = re.compile(r"升级施压|压力提醒|加强催促|升级提醒", re.I)
FULL_COMPLETION = re.compile(r"完整结项报告|结项报告", re.I)
PRE_REVIEW = re.compile(r"预审反馈|联络员预审", re.I)


def _topic_id(value: str) -> str:
    text = str(value or "").strip()
    if text.isdigit():
        return text
    match = re.fullmatch(
        r"https?://talk\.nervos\.org/t/(?:[^/?#]+/)?(\d+)(?:[/?#].*)?",
        text, re.IGNORECASE)
    return match.group(1) if match else ""


def resolution_fingerprint(meeting_id: str, index: int, resolution: dict) -> str:
    payload = {"meeting_id": str(meeting_id), "index": index, "resolution": resolution}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def validated_resolution(meeting: dict, meeting_id: str, index: int,
                         fingerprint: str, topic_id: str = "") -> dict:
    if not meeting_id or str(meeting.get("id")) != str(meeting_id):
        raise ValueError("会议不一致，请重新读取匹配清单")
    resolutions = meeting.get("resolutions") or []
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(resolutions):
        raise ValueError("决议索引无效，请重新读取匹配清单")
    resolution = resolutions[index]
    expected = resolution_fingerprint(meeting_id, index, resolution)
    if not fingerprint or not hmac.compare_digest(str(fingerprint), expected):
        raise ValueError("决议指纹已变化，请重新读取匹配清单")
    linked_id = _topic_id(resolution.get("main_post_url") or "")
    if topic_id and linked_id and linked_id != str(topic_id):
        raise ValueError("决议关联主帖与当前帖子不一致")
    return resolution


def unique_resolution_for_topic(meeting: dict, topic_id: str) -> tuple[int, dict]:
    matches = [(index, resolution) for index, resolution in enumerate(meeting.get("resolutions") or [])
               if _topic_id(resolution.get("main_post_url") or "") == str(topic_id)]
    if len(matches) != 1:
        raise ValueError("无法唯一匹配当前 Topic 的会议决议，请回到匹配清单核对")
    return matches[0]


def topic_tags(topic: dict) -> list[str]:
    result = []
    for value in topic.get("tags") or []:
        if isinstance(value, str):
            name = value.strip()
        elif isinstance(value, dict):
            name = str(value.get("name") or value.get("slug") or "").strip()
        else:
            name = ""
        if name:
            result.append(name)
    return result


def _template_choice(resolution: dict) -> tuple[str, str, str]:
    decision = str(resolution.get("decision") or "").strip()
    note = str(resolution.get("note") or "").strip()
    if NO_REPLY.search(note):
        return "skip", "", "备注明确说明本次无需回复"
    if not decision:
        return "blocked", "", "决议缺失，无法安全起草"
    if FOLLOW_UP.search(note) or PRESSURE_REMINDER.search(note) or FINAL_REMINDER.search(note):
        if FINAL_REMINDER.search(note):
            return "generate", "周报互动-最后通牒", "备注明确包含最后期限或最后通牒"
        if PRESSURE_REMINDER.search(note):
            return "generate", "周报互动-压力提醒", "备注明确要求升级提醒强度"
        return "generate", "周报互动-轻柔提醒", "简单催促默认采用轻柔提醒"
    if decision in DECISION_TEMPLATES:
        return "generate", DECISION_TEMPLATES[decision], f"决议“{decision}”对应目标标签通知模板"
    if decision == "完成":
        if FULL_COMPLETION.search(note):
            return "generate", "结项报告模板", "备注明确要求完整结项报告"
        return "generate", SIMPLE_TEMPLATE, "普通完成确认采用简洁决议通知"
    if decision in {"预审", "反馈"} and PRE_REVIEW.search(note):
        return "generate", "预审反馈", "备注明确要求联络员预审反馈且无正式委员会结论"
    return "generate", SIMPLE_TEMPLATE, "无合适专用模板，采用简洁决议通知"


def resolve_draft_inputs(templates: dict, topic: dict, history: dict, *, requested: str = "",
                         role_author: str = "", fallback: str = "", batch: bool = False,
                         resolution=None, opinions=None, supplement="", matter="", outcome="",
                         pre_review_outcome="") -> dict:
    automatic = requested == role_reply_templates.AUTO_TEMPLATE
    preferred = templates.get(requested) if not automatic else None
    if requested and not automatic and preferred is None:
        raise ValueError("请选择有效模板")
    if not fallback:
        fallback = _template_choice(resolution)[1] if resolution else SIMPLE_TEMPLATE
    fallback = fallback if fallback in templates else SIMPLE_TEMPLATE
    default_kind = templates.get(fallback, {}).get("structure", {}).get("kind", "reply")
    kind = preferred.get("structure", {}).get("kind", default_kind) if preferred and not batch else default_kind
    applicant = (latest_applicant_reply(topic, history)
                 if kind == "reply" and not resolution and not supplement else None)
    basis = draft_situations.build(
        topic_tags(topic), resolution=resolution, opinions=opinions, kind=kind, supplement=supplement,
        matter=matter, outcome=outcome, pre_review_outcome=pre_review_outcome, applicant_reply=applicant)
    reason = ""
    warnings = []
    payment_template = (requested in {first_payment.NAME, first_payment.GENERAL_NAME}
                        or (preferred or {}).get("role_template", {}).get("matter") == "payment")
    if kind == "reply" and (not requested or automatic or payment_template):
        notes = [str((resolution or {}).get("note") or ""), supplement,
                 *(row["note"] for row in (opinions or {}).get("items", []))]
        payment = first_payment.facts(notes, required=requested == first_payment.NAME and not batch)
        if requested != first_payment.NAME:
            later_payment = first_payment.later_facts(notes, required=not payment and payment_template and not batch)
            if payment and later_payment:
                raise first_payment.FirstPaymentError("本轮材料含多笔不同期次的打款，请单独提供要通知的那一笔。")
            payment = payment or later_payment
        if payment:
            if ((opinions or {}).get("conflict") and not resolution
                    or basis["conclusion"]["id"] in {"deferred", "rejected", "closed"}):
                raise first_payment.FirstPaymentError("打款材料与本次决议或表态有冲突，请先核对。")
            source = "本次提供的打款记录"
            basis["request"] = {"ids": ["payment"], "label": draft_situations.MATTERS["payment"], "source": source}
            basis["conclusion"] = {"id": "confirmed", "label": draft_situations.OUTCOMES["confirmed"],
                                   "source": source}
            if payment_template:
                payment_name = requested
            elif payment["first"]:
                payment_name = first_payment.NAME
            else:
                payment_name = (role_reply_templates.match(templates, role_author, basis, payment_record=True)
                                or first_payment.GENERAL_NAME)
            if payment_name not in templates:
                raise first_payment.FirstPaymentError("打款通知模板不可用。")
            return {"template": payment_name, "draft_situation": basis, "applicant_reply": None,
                    "reason": "按明确的付款记录匹配固定模板", "warnings": [], "payment": payment}
        if payment_template:
            warnings.append("本项没有确认实际打款，已重新匹配模板")
            preferred = None
            automatic = True
    if preferred is not None and batch:
        role = preferred.get("role_template") or {}
        subjects = basis["request"]["ids"]
        decision = basis["conclusion"]["id"]
        expected_outcomes = {name: draft_situations.MEETING_OUTCOMES.get(result)
                             for result, name in DECISION_TEMPLATES.items()}
        expected = expected_outcomes.get(requested)
        incompatible = (
            preferred.get("structure", {}).get("kind", default_kind) != default_kind
            or (role and subjects != ["unknown"] and subjects != [role["matter"]])
            or (role and decision != "unknown" and decision not in role["outcomes"])
            or (expected and decision not in {"unknown", expected})
            or ((role or expected) and opinions and opinions["conflict"] and not resolution
                and (expected or "unknown" not in role["outcomes"]))
        )
        if incompatible:
            warnings.append(f"所选模板「{requested}」与本项材料不符，按本项重新匹配")
            preferred = None
            automatic = True
    if preferred is not None:
        name = requested
        reason = "采用页面所选模板"
    else:
        choice = role_reply_templates.match(templates, role_author, basis, kind) if automatic and role_author else ""
        name = choice or fallback
        if choice:
            reason = "按项目阶段、诉求和结论匹配当前委员的模板"
        elif automatic:
            if kind == "reply" and basis["project_stage"]["id"] == "in_progress" and name == DECISION_TEMPLATES["待定"]:
                name = SIMPLE_TEMPLATE
            warnings.append(f"没有匹配的角色模板，采用「{name}」")
    if name not in templates:
        raise ValueError("所需模板及简洁决议通知模板均不可用")
    return {"template": name, "draft_situation": basis, "applicant_reply": applicant,
            "reason": reason, "warnings": warnings}


def _new_item(meeting: dict, index: int, resolution: dict) -> dict:
    return {
        "resolution_index": index,
        "resolution_fingerprint": resolution_fingerprint(str(meeting.get("id") or ""), index, resolution),
        "project": str(resolution.get("project") or ""),
        "decision": str(resolution.get("decision") or ""),
        "round": str(resolution.get("round") or ""),
        "budget": str(resolution.get("budget") or ""),
        "note": str(resolution.get("note") or ""),
        "main_post_url": str(resolution.get("main_post_url") or ""),
        "topic_id": "", "title": "", "current_tags": [],
        "template": "", "match_reason": "",
        "action": "blocked", "selected": False, "requires_confirmation": False,
        "warnings": [], "status": "blocked", "error": "",
    }


def plan_meeting_drafts(meeting: dict, *, templates: dict,
                        topic_loader: Callable[[str], dict],
                        post_matcher: Callable[[str], str],
                        draft_guard: Callable[[str, str], dict] | None = None,
                        committee_members: set[str] | None = None, role_author: str = "",
                        opinions_by_topic: dict | None = None, requested_template: str = "") -> dict:
    items = []
    for index, resolution in enumerate(meeting.get("resolutions") or []):
        item = _new_item(meeting, index, resolution)
        action, template, reason = _template_choice(resolution)
        item.update(action=action, template=template, match_reason=reason,
                    status={"generate": "pending", "skip": "skipped"}.get(action, "blocked"))
        if action == "skip":
            items.append(item)
            continue
        if action == "blocked":
            item["error"] = reason
            items.append(item)
            continue
        if template not in templates:
            item["warnings"].append(f"模板“{template}”不可用，回退为“{SIMPLE_TEMPLATE}”")
            template = SIMPLE_TEMPLATE
            item["template"] = template
        if template not in templates:
            item["action"] = "blocked"
            item["status"] = "blocked"
            item["error"] = "所需模板及简洁决议通知模板均不可用"
            items.append(item)
            continue

        url = item["main_post_url"]
        matched_by_name = False
        if not url:
            try:
                url = str(post_matcher(item["project"]) or "")
            except Exception:
                url = ""
            matched_by_name = True
        topic_id = _topic_id(url)
        if not topic_id:
            item["action"] = "blocked"
            item["status"] = "blocked"
            item["error"] = ("未找到项目名对应的唯一主帖" if matched_by_name and not url
                             else "主帖 URL 无效，必须为 Nervos Talk Topic 链接")
            items.append(item)
            continue
        item["main_post_url"] = url
        item["topic_id"] = topic_id
        if matched_by_name:
            item["match_reason"] += "；通过项目名唯一匹配主帖"
        try:
            topic = topic_loader(topic_id)
        except Exception as exc:
            item["action"] = "blocked"
            item["status"] = "blocked"
            item["error"] = f"无法读取主帖：{type(exc).__name__}"
            items.append(item)
            continue
        item["title"] = str(topic.get("title") or item["project"])
        item["current_tags"] = topic_tags(topic)
        opinions = (opinions_by_topic or {}).get(topic_id)
        if opinions:
            item["committee_opinions"] = opinions
            if opinions["conflict"] or (opinions["decision"] and opinions["decision"] != item["decision"]):
                item["warnings"].append("会前表态与纪要有分歧，正式结论以本议项纪要为准")
        history = reply_history(topic, committee_members or set())
        try:
            choice = resolve_draft_inputs(
                templates, topic, history, role_author=role_author, batch=True, fallback=template,
                resolution=resolution, opinions=opinions,
                requested=requested_template or (role_reply_templates.AUTO_TEMPLATE if role_author else ""))
        except first_payment.FirstPaymentError as exc:
            item.update(action="blocked", status="blocked", error=str(exc))
            items.append(item)
            continue
        template = item["template"] = choice["template"]
        item["draft_situation"] = choice["draft_situation"]
        item["warnings"].extend(choice["warnings"])
        if choice["reason"]:
            item["match_reason"] = choice["reason"]
        if committee_members is not None:
            item["reply_history"] = history
        if "tags" not in topic:
            item["warnings"].append("主帖未返回当前标签；已保留空标签快照")
        item["selected"] = True
        if draft_guard:
            try:
                guard = draft_guard(topic_id, template)
                item["selected"] = bool(guard.get("selected", True))
                item["requires_confirmation"] = bool(guard.get("requires_confirmation", False))
                item["warnings"].extend(str(value) for value in guard.get("warnings") or [])
            except Exception as exc:
                item["action"] = "blocked"
                item["status"] = "blocked"
                item["selected"] = False
                item["error"] = f"无法检查已有草稿：{type(exc).__name__}"
        items.append(item)
    return {
        "meeting_id": str(meeting.get("id") or ""),
        "meeting_date": str(meeting.get("date") or ""),
        "meeting_title": str(meeting.get("title") or ""),
        **_plan_summary(items),
    }


def _plan_summary(items: list[dict]) -> dict:
    return {
        "items": items,
        "total": len(items),
        "ready": sum(item["action"] == "generate" for item in items),
        "skipped": sum(item["action"] == "skip" for item in items),
        "blocked": sum(item["action"] == "blocked" for item in items),
    }


def plan_opinion_drafts(week: str, opinions_by_topic: dict, *, templates: dict,
                        topic_loader: Callable[[str], dict], draft_guard: Callable[[str, str], dict],
                        role_author: str = "", committee_members: set[str] | None = None,
                        requested_template: str = role_reply_templates.AUTO_TEMPLATE) -> dict:
    items = []
    for topic_id, opinions in opinions_by_topic.items():
        item = _new_item({}, 0, {"project": f"#{topic_id}", "main_post_url": f"https://talk.nervos.org/t/{topic_id}"})
        item.update(topic_id=topic_id, committee_opinions=opinions,
                    decision=opinions["decision"] or ("意见待协调" if opinions["conflict"] else "仅具体意见"))
        items.append(item)
        try:
            topic = topic_loader(topic_id)
        except Exception as exc:
            item["error"] = f"无法读取主帖：{type(exc).__name__}"
            continue
        item["title"] = str(topic.get("title") or item["project"])
        item["current_tags"] = topic_tags(topic)
        notes = [row["note"] for row in opinions["items"] if row["note"]]
        if notes and not (opinions["decision"] or opinions["conflict"]) and all(NO_REPLY.search(note) for note in notes):
            item.update(action="skip", status="skipped", match_reason="已登记的具体意见均说明本轮无需回复")
            continue
        history = reply_history(topic, committee_members or set())
        try:
            choice = resolve_draft_inputs(templates, topic, history, requested=requested_template,
                                          role_author=role_author, opinions=opinions, batch=True)
        except first_payment.FirstPaymentError as exc:
            item["error"] = str(exc)
            continue
        template = choice["template"]
        guard = draft_guard(topic_id, template)
        item.update(action="generate", status="pending", template=template, draft_situation=choice["draft_situation"],
                    match_reason=choice["reason"] or "按已保存的会前意见起草，等候人工审阅",
                    selected=guard["selected"], requires_confirmation=guard["requires_confirmation"],
                    warnings=[*choice["warnings"], *guard["warnings"]], reply_history=history)
        if opinions["conflict"]:
            item["warnings"].append("委员表态有分歧，采用中性表述，留待委员会确认")
    return {"kind": "committee_opinions", "week": week, **_plan_summary(items)}
