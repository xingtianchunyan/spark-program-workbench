"""Deterministic meeting-to-draft planning; no AI, database writes or publishing."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from . import committee_writing, decision_guard, draft_situations, execution_decisions, execution_replies
from . import first_payment, meeting_agenda, role_reply_templates, settlement, pending_timeout
from .draft_templates import latest_applicant_reply, reply_history
from .execution_decisions import COMBINED, INTERIM, check_execution
from .forum import TALK_TOPIC_PATH


SIMPLE_TEMPLATE = "简洁决议通知"


def standalone_request(data: dict) -> bool:
    """Only the single-topic form opts out. A blank meeting is also used by committee cards."""
    if type(data.get("standalone", False)) is not bool:
        raise ValueError("单帖起草方式无效，请刷新后重试")
    if not data.get("standalone"):
        return False
    if (data.get("meeting_id") or data.get("opinion_week") or any(field in data for field in (
            "minutes_batch", "minutes_phase", "minutes_selection", "resolution_index",
            "resolution_fingerprint", "notice_format", "opinion_batch", "opinion_fingerprint",
            "confirm_formal_review"))):
        raise ValueError("不关联的单帖不能同时指定会议、决议或评审意见，请重新选择起草方式")
    return True


def protected_source(basis: dict) -> bool:
    """A free-form rewrite cannot discard the original review or decision."""
    context = basis.get("draft_context") or {}
    return (basis.get("resolution_index") is not None
            or any(basis.get(k) for k in ("meeting_id", "resolution", "minutes_batch",
                                          "notice_format", "committee_opinions", "pre_review_decision"))
            or any(context.get(k) for k in ("committee_opinions", "notice_format", "fixed_decision",
                                            "settlement_receipt", "approval")))


DECISION_TEMPLATES = {
    "通过": "Approved (通过通知)",
    "待定": "Pending (打回待完善)",
    "拒绝": "Rejection (拒绝通知)",
    "关闭": "关停通知",
}
APPLICATION_TEMPLATES = {"approved": "立项 · 通过", "conditional": "立项 · 有条件通过",
                         "deferred": "立项 · 待补材料", "rejected": "立项 · 拒绝"}
SCENE_TEMPLATES = {"milestone": "里程碑评审", "funding": "拨款审批",
                   "change": "预算、范围或工期变更", "progress": "周报互动-鼓励"}
APPROVAL_TEMPLATES = {APPLICATION_TEMPLATES[key] for key in ("approved", "conditional")}
_FUNDING_TEMPLATES = {"approve": "拨款 · 同意", "defer": "拨款 · 暂缓", "decline": "拨款 · 本期不批准"}
_REMINDERS = {"first": "进展 · 首次更新提醒", "gentle": "周报互动-轻柔提醒",
              "strong": "周报互动-压力提醒", "final": "周报互动-最后通牒"}
_REPORTS = {"完成": "结项报告模板", "关闭": "关停通知"}
_LEGACY_FALLBACKS = {
    **{key: "拨款审批" for key in _FUNDING_TEMPLATES.values()},
    "里程碑 · 通过评审": "里程碑评审", "里程碑 · 未通过评审": "里程碑评审",
    "进展 · 日常回应": "周报互动-鼓励", "结项 · 待补材料": "提醒结项",
    **{APPLICATION_TEMPLATES[draft_situations.MEETING_OUTCOMES[d]]: DECISION_TEMPLATES[d]
       for d in ("通过", "待定", "拒绝")},
    APPLICATION_TEMPLATES["conditional"]: DECISION_TEMPLATES["通过"],
}
UNCONDITIONAL_APPROVAL = re.compile(
    r"(?<!非)(?<!不是)(?<!无法)无条件|不附(?:加|带)?(?:任何)?条件|没有(?:附加)?条件|无需附加条件|"
    r"(?<!not )\bunconditional(?:ly)?\b|\b(?:no|without) (?:additional )?conditions\b", re.I)
CONDITIONAL_APPROVAL = re.compile(
    r"有条件(?:地?通过|批准|立项|同意|[，,。；;：:\s]|$)|附(?:加|带)?条件|条件(?:是|为|[:：])|"
    r"前提(?:是|为|[:：])|以.{1,40}为(?:条件|前提)|需先(?:提供|确认|补充|提交|完成)|"
    r"仅(?:限|保留|资助)|只(?:资助|保留)|删去|去掉|移除|不(?:在|纳入|含).{0,12}(?:范围|本轮)|"
    r"本(?:轮|次)(?:仅|只|不含|不包括|不资助)|"
    r"\b(?:subject to|contingent on|provided that|conditional(?:ly)? approv|limited to|exclude[ds]?\b)", re.I)
_OFFER_AMOUNT = re.compile(
    r"(原申请|原预算|申请金额|requested|核准|获批|批准|批|最终|建议|approved|suggested)"
    r"\s*(?:金额|预算|资助)?\s*[:：为]?\s*(?:\$|USD\s*)\s*(\d+(?:,\d{3})*(?:\.\d+)?)", re.I)
NO_REPLY = re.compile(
    r"(?:^|[，,。；;：:\n])\s*(?:[-*]\s*)?(?:(?:本次|本周|本轮|目前|这周)?\s*"
    r"(?:(?:暂不|无需|无须|不需要|不用|不)回复|暂无沟通)|no\s+reply\s+needed)", re.I)
FOLLOW_UP = re.compile(r"简单催促|催更|提醒更新|催促|进度提醒|weekly\s+reminder|remind", re.I)
FINAL_REMINDER = re.compile(r"(?:发出|发送|发布|发)[^。；\n]{0,15}(?:最后通牒|最终通知)|(?:send|issue) (?:a |the )?(?:final notice|ultimatum)", re.I)
PRESSURE_REMINDER = re.compile(r"升级施压|压力提醒|加强催促|升级提醒", re.I)
FULL_COMPLETION = re.compile(r"完整结项报告|结项报告", re.I)
PRE_REVIEW = re.compile(r"预审反馈|联络员预审", re.I)


class DraftNeedsConfirmation(ValueError):
    pass


class CommitteeReviewConfirmation(DraftNeedsConfirmation):
    def __init__(self, snapshot):
        super().__init__("委员会表态尚未形成明确多数，请确认本轮立项评审结论。")
        self.details = {key: snapshot[key] for key in ("fingerprint", "votes", "suggested_decision")}


def _voting_notes(opinions, decision):
    return [{**row, "note": committee_writing.public_text(row["note"])}
            for row in (opinions or {}).get("items", [])
            if row["username"] in meeting_agenda.VOTING_MEMBERS
            and meeting_agenda.OPINION_GROUP.get(row["decision"]) == decision]


@dataclass
class OpinionSource:
    number: str = ""
    blocked: bool = False
    skipped: str = ""
    deferred: str = ""
    records: list[tuple[dict, int]] = field(default_factory=list)

    def version(self):
        rows = [resolution_fingerprint(meeting["id"], index, meeting["resolutions"][index])
                for meeting, index in self.records]
        return self.number, self.blocked, self.skipped, self.deferred, rows


def opinion_records(week, meetings, rounds=None):
    """Index explicit topic links only, keeping the original row index for validation."""
    from .business_records import date_week, round_number

    result = {}
    for topic, info in (rounds or {}).items():
        skipped = info.get("skipped_ballot") or []
        result[topic] = OpinionSource(
            number=round_number(info.get("number")), blocked=bool(info.get("warning") or info.get("pending_host")),
            skipped=skipped[1] if len(skipped) == 2 and skipped[0] == info.get("number") else "",
            deferred=info.get("deferred_fingerprint", ""))
    for meeting in meetings:
        if not meeting.get("id") or date_week(meeting.get("date")) != week:
            continue
        for index, row in enumerate(meeting.get("resolutions") or []):
            topic = _topic_id(row.get("main_post_url"))
            if not topic or not row.get("decision") or row["decision"] in ("预审", "反馈"):
                continue
            source = result.setdefault(topic, OpinionSource())
            recorded = round_number(row.get("round"))
            if source.number and recorded and source.number != recorded:
                continue
            source.records.append((meeting, index))
    return result


def opinion_record(opinions, source, *, outcome="", confirm=False):
    """Both preview and generation must agree on the source of a formal decision."""
    decision = opinions.get("decision")
    if confirm and not opinions.get("confirmed_majority"):
        decision = next((d for d in meeting_agenda.PRIMARY_OPINIONS
                         if draft_situations.MEETING_OUTCOMES[d] == outcome), "")
    elif not opinions.get("confirmed_majority"):
        return None
    if not source:
        return None
    if source.blocked or opinions["fingerprint"] in (source.skipped, source.deferred):
        raise DraftNeedsConfirmation("本项待主持人确认、已跳过或材料有变化，请在周纪要核对后再起草")
    records = source.records
    if not records:
        return None
    if len(records) != 1:
        raise DraftNeedsConfirmation("同周同帖存在多条正式纪要，请从会议决议清单核对后起草")
    meeting, index = records[0]
    row = meeting["resolutions"][index]
    # Older in-progress ballots used the generic choice even for milestone acceptance.
    legacy_pass = (row.get("weekly_phase") == "in_progress" and row["decision"] == "通过评审"
                   and decision == "通过" and not row.get("review_scene"))
    if not legacy_pass and row["decision"] != decision and (row["decision"], decision) != ("有条件通过", "通过"):
        raise DraftNeedsConfirmation("同周同帖的正式纪要与表态冲突，请从会议决议清单核对后起草")
    if decision in ("待定", "拒绝") and not committee_writing.public_text(str(row.get("note") or "")):
        raise DraftNeedsConfirmation("正式纪要缺少可公开的理由，请在周纪要核对后起草")
    return meeting, index


def _revised_offer(note, budget):
    # A different offer is a cue to review terms, not permission to use a suggested amount.
    requested, offered = set(), set()
    if re.fullmatch(r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*USD)?", budget, re.I):
        offered.add(Decimal(re.sub(r"[^\d.]", "", budget)))
    for label, amount in _OFFER_AMOUNT.findall(note):
        group = requested if label.lower() in {"原申请", "原预算", "申请金额", "requested"} else offered
        group.add(Decimal(amount.replace(",", "")))
    return bool(requested and offered and requested != offered)


def _has_condition(note, budget):
    clauses = re.split(r"[。；;\n]", note)
    for clause in clauses:
        if not re.match(r"\s*(?:此前|上次|之前|原计划|previously\b)", clause, re.I):
            for pattern in (CONDITIONAL_APPROVAL, draft_situations.OFFER_CHANGE):
                if any(not re.search(r"(?:无[需须]|不必|不|不用|不需要|没有|不同意|不建议)\s*$", clause[:match.start()])
                       for match in pattern.finditer(clause)):
                    return True
    return _revised_offer(note, budget)


def approval_template(*, resolution=None, opinions=None, supplement="", requested="") -> str:
    """Choose the shape of an approved application, never its amount or decision."""
    # A recorded decision supersedes earlier proposals, including proposed conditions.
    if resolution:
        if resolution.get("decision") == "有条件通过":
            return APPLICATION_TEMPLATES["conditional"]
        texts = [committee_writing.public_text(str(resolution.get("note") or ""))]
    else:
        texts = [row["note"] for row in _voting_notes(opinions, "通过")]
    for group in (texts, [committee_writing.public_text(supplement)]):
        if any(UNCONDITIONAL_APPROVAL.search(note) for note in group):
            return APPLICATION_TEMPLATES["approved"]
        if any(_has_condition(note, str((resolution or {}).get("budget") or "")) for note in group):
            return APPLICATION_TEMPLATES["conditional"]
    return requested if requested in APPROVAL_TEMPLATES else APPLICATION_TEMPLATES["approved"]


def _topic_id(value: str) -> str:
    text = str(value or "").strip()
    if text.isdigit():
        return text
    match = re.fullmatch(
        r"https?://talk\.nervos\.org" + TALK_TOPIC_PATH + r"(?:[/?#].*)?",
        text, re.IGNORECASE)
    return match["topic"] if match else ""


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


def initial_review_topic(topic: dict, internal_pre_review=False) -> bool:
    return isinstance(topic.get("tags"), list) and (
        not topic["tags"] or internal_pre_review and not draft_situations.stage_tags(topic_tags(topic)))


def completion_format(template):
    if template == _REPORTS["完成"]:
        return "report"
    if template in ("结项 · 确认完成", "结项 · 部分验收"):
        return "short"
    return ""


def output_resolution(row, notice_format="", *, template="", minutes_batch=False):
    """Select one document without changing the original resolution or its fingerprint."""
    if settlement.applicable(row):
        if minutes_batch:
            if notice_format and notice_format != "short":
                raise DraftNeedsConfirmation("周纪要只生成结项简短回复，请单独起草正式结项报告")
            notice_format = "short"
        elif not notice_format:
            notice_format = completion_format(template) or "short"
    elif not notice_format:
        return row
    if (row.get("review_scene") != "final" or row.get("decision") not in execution_replies.COMPLETIONS
            or notice_format not in ("short", "report")):
        raise DraftNeedsConfirmation("只有已批准结项的决议可以分别生成结项回复和公开报告")
    return {**row, "notice_format": notice_format}


def _recorded_template(row, options):
    decision = row["decision"]
    if decision == pending_timeout.DECISION:
        return pending_timeout.TEMPLATE
    subject = options.get("reply_matter")
    if decision == INTERIM:
        return SIMPLE_TEMPLATE
    if options.get("review_scene"):
        if options.get("notice_format") == "report":
            return "结项报告模板" if decision in execution_replies.COMPLETIONS else "关停通知"
        if decision == "待补充说明":
            return "结项 · 待补材料" if options["review_scene"] == "final" else "里程碑 · 待补材料"
        if decision == "提醒更新":
            return _REMINDERS[options["reminder_level"]]
        return {
            "肯定与鼓励": "周报互动-鼓励", "回应问题": "进展 · 日常回应",
            "通过评审": "里程碑 · 通过评审", "通过并结项": "结项 · 确认完成",
            "部分通过并结项": "结项 · 部分验收", "关停项目": "关闭 · 简短通知",
            "关停并部分拨款": "关停 · 酌情拨款", "关停且不再拨款": "关停 · 不再拨款",
        }[decision]
    if decision in _REPORTS:
        if options.get("notice_format") == "report":
            return _REPORTS[decision]
        return "结项 · 确认完成" if decision == "完成" else "关闭 · 简短通知"
    if decision == "提醒更新":
        return "进展 · 日常回应" if subject == "progress" else _REMINDERS[options["reminder_level"]]
    if subject == "funding":
        return _FUNDING_TEMPLATES[options["funding_action"]]
    if subject == "completion":
        return "结项 · 待补材料"
    if subject == "milestone":
        return "里程碑 · 未通过评审" if decision == "未通过评审" else "里程碑 · 通过评审"
    if decision in ("通过", "有条件通过"):
        return approval_template(resolution=row)
    return APPLICATION_TEMPLATES[draft_situations.MEETING_OUTCOMES[decision]]


_CURRENT_RULING = re.compile(
    r"^(?:本次|本期|本轮|委员会|已决定|决定|已经|已)*"
    r"(?:批准|同意|拒绝|暂缓|不予|不批准|暂时?不(?:予)?批准|(?:未|不)?通过评审|"
    r"(?:M\d+\s*)?(?:里程碑|评审|验收)|M\d+\s*(?:已|未|不)?通过|"
    r"(?:中期|首期|第.期)?(?:资金申请|拨款申请|尾款|中期款|拨款)|结项|终止|关闭)", re.I)


def _recorded_conflict(row, receipt=None):
    """Only check explicit, current rulings. Background never supplies a decision."""
    decision = row["decision"]
    if decision == INTERIM:
        return ""
    note = committee_writing.public_text(str(row.get("note") or ""))
    if receipt:
        note = settlement.public_evidence(note)
    for clause in re.split(r"[。；;，\n]|,(?!\d)", note):
        text = clause.strip(" \t-*")
        if not text or text.endswith(("？", "?")):
            continue
        if decision in ("通过", "有条件通过", "待定", "拒绝"):
            # Grant terms can legitimately mention installments, prior amounts,
            # weekly reporting, and limitations on deliverables.
            if (re.match(r"(?:另有拨款申请|另需复核\s*M\d+|催促补交|(?:首款|尾款)?已(?:打款|支付|发放))", text)
                    or re.match(r"(?:拒绝立项|立项拒绝|立项未通过)", text) and decision != "拒绝"
                    or re.match(r"(?:通过立项|立项通过|有条件通过立项)", text) and decision in ("待定", "拒绝")):
                return "备注含其他事项或与立项决定冲突，请核对周纪要后分别起草"
            continue
        if decision in _REPORTS:
            # An earlier milestone result may explain a terminal decision.
            if not re.match(r"^(?:本次|委员会|已决定|决定)*(?:结项|项目结项|同意结项|终止|关闭)", text):
                continue
            if decision == "关闭" and not row.get("closure_scope"):
                continue
        elif not _CURRENT_RULING.match(text):
            continue
        try:
            decision_guard.validate_body(text, row)
        except ValueError:
            return "备注与本次决定、期次或金额不一致，请在纪要中核对回复事项和拨款处理"
    return ""


def _template_choice(resolution: dict) -> tuple[str, str, str]:
    decision = str(resolution.get("decision") or "").strip()
    if decision == pending_timeout.DECISION and not resolution.get("timeout_basis"):
        return "blocked", "", "请在周纪要中核实申请人超时依据后，再确认关停申请"
    note = str(resolution.get("note") or "").strip()
    if decision == "暂无沟通":
        return "skip", "", "本轮暂无沟通，无需回复"
    if NO_REPLY.search(note) and not resolution.get("review_scene"):
        return "skip", "", "备注明确说明本次无需回复"
    if decision == "预审" or decision == "反馈" and PRE_REVIEW.search(note):
        return "skip", "", "内部预审供委员会评审参考"
    if not decision:
        return "blocked", "", "决议缺失，无法安全起草"
    if (decision in execution_decisions.BALLOTS and decision not in draft_situations.EXECUTION
            and not resolution.get("review_scene")):
        return "blocked", "", "执行决议缺少评审事项，请核对周纪要"
    try:
        options = execution_decisions.reply_options(resolution)
        receipt = settlement.receipt(dict(resolution, **options))
        if decision in draft_situations.EXECUTION and not resolution.get("review_scene"):
            check_execution(decision, resolution.get("budget"), note)
    except ValueError as exc:
        return "blocked", "", str(exc)
    if draft_situations.structured(resolution):
        phase = resolution.get("weekly_phase") or resolution.get("phase")
        if (resolution.get("phase") and not _same_phase(resolution["phase"], phase)
                or phase and (not isinstance(phase, str) or not execution_decisions.allowed(phase, decision))):
            return "blocked", "", "决议与当前项目阶段不一致，请核对周纪要"
        conflict = _recorded_conflict(resolution, receipt)
        if conflict:
            return "blocked", "", conflict
        template = _recorded_template(resolution, options)
        reason = ("仅确认收到材料，仍在评审，不承诺结论或拨款" if decision == INTERIM
                  else "按纪要决议和回复事项匹配「" + template + "」")
        return "generate", template, reason
    # Older imports can have no stage or structured choices. Only use affirmative
    # public instructions for their legacy reminder/report shortcuts.
    if decision == "有条件通过":
        decision = "通过"
    instructions = "\n".join(s.strip() for s in re.split(r"[。；;，,\n]", committee_writing.public_text(note))
                             if not re.search(r"上次|此前|之前|不必|不要|不需要|无需|不用|无须|未曾|不发送|do not", s, re.I))
    if decision not in _REPORTS and any(p.search(instructions) for p in (FOLLOW_UP, PRESSURE_REMINDER, FINAL_REMINDER)):
        if FINAL_REMINDER.search(instructions):
            return "generate", "周报互动-最后通牒", "备注明确要求发出最后通知"
        if PRESSURE_REMINDER.search(instructions):
            return "generate", "周报互动-压力提醒", "备注明确要求升级提醒强度"
        return "generate", "周报互动-轻柔提醒", "简单催促默认采用轻柔提醒"
    if decision in DECISION_TEMPLATES:
        return "generate", DECISION_TEMPLATES[decision], f"决议“{decision}”对应目标标签通知模板"
    if decision == "完成":
        if FULL_COMPLETION.search(instructions):
            return "generate", "结项报告模板", "备注明确要求完整结项报告"
        return "generate", SIMPLE_TEMPLATE, "普通完成确认采用简洁决议通知"
    return "generate", SIMPLE_TEMPLATE, "无合适专用模板，采用简洁决议通知"


def _same_phase(left, right):
    return left == right or left in ("submitted", "pre_review") and right in ("submitted", "pre_review")


def _recorded_inputs(templates, basis, template, reason, requested, batch):
    """Use one routing table for the batch preview, single item and final generation."""
    kind = "report" if template in _REPORTS.values() else "reply"
    candidates = [template, _LEGACY_FALLBACKS.get(template)]
    if kind == "reply":
        candidates.append(SIMPLE_TEMPLATE)
    name = next((key for key in candidates if key and key in templates and
                 templates[key].get("structure", {}).get("kind", kind) == kind), None)
    if not name:
        raise DraftNeedsConfirmation(f"未找到适用的「{template}」模板，请先核对模板设置")
    warnings = []
    if name != template:
        warnings.append(f"模板「{template}」不可用，回退为「{name}」")
    allowed = [*candidates, role_reply_templates.AUTO_TEMPLATE]
    if core := templates.get(template, {}).get("core_key"):
        allowed.append(core)
    if template in APPROVAL_TEMPLATES:
        allowed.extend(APPROVAL_TEMPLATES)
    if requested and requested not in allowed:
        if not batch:
            raise DraftNeedsConfirmation(f"所选模板与本轮决议不符，请按纪要选择「{template}」")
        warnings.append(f"所选模板与本轮决议不符，按纪要重新匹配「{name}」")
    return dict(template=name, draft_situation=basis, applicant_reply=None, warnings=warnings,
                reason=reason, needs_review=False)


def resolve_draft_inputs(templates: dict, topic: dict, history: dict, *, requested: str = "",
                         role_author: str = "", fallback: str = "", batch: bool = False,
                         resolution=None, opinions=None, supplement="", matter="", outcome="",
                         initial_review=False, confirm_formal_review=False, minutes_batch=False,
                         minutes_phase="", manual_payment=None) -> dict:
    if resolution:
        # A manually imported row may acquire its phase only in the weekly view.
        # The server binds minutes_phase to the checked row, not to the client payload.
        # Keep the original resolution unchanged for fingerprint validation.
        if resolution.get("phase") and not resolution.get("weekly_phase"):
            resolution = {**resolution, "weekly_phase": resolution["phase"]}
        if minutes_batch:
            if minutes_phase and resolution.get("weekly_phase") and not _same_phase(
                    resolution["weekly_phase"], minutes_phase):
                raise DraftNeedsConfirmation("项目阶段与周纪要的来源不一致，请先核对")
            if not resolution.get("weekly_phase"):
                stages = draft_situations.stage_tags(topic_tags(topic))
                phase = minutes_phase or (next(iter(stages)) if len(stages) == 1 else
                                          "pre_review" if initial_review else "")
                if phase in ("in_progress", "pending", "pre_review", "submitted"):
                    resolution = {**resolution, "weekly_phase": phase}
        action, meeting_template, meeting_reason = _template_choice(resolution)
        if action != "generate":
            raise DraftNeedsConfirmation(meeting_reason)
        fallback = fallback or meeting_template
        if resolution.get("weekly_phase") or minutes_batch:
            # Recorded terms take precedence. Do not turn individual remarks
            # into fresh conditions, facts about payments, or a status change.
            opinions = None
    elif (opinions and not (opinions["decision"] or opinions["conflict"])
          and any(row["note"] for row in opinions["items"])
          and all(NO_REPLY.search(row["note"]) for row in opinions["items"] if row["note"])):
        raise DraftNeedsConfirmation("本轮记录明确无需回复。")
    automatic = requested == role_reply_templates.AUTO_TEMPLATE
    preferred = templates.get(requested) if not automatic else None
    if requested and not automatic and preferred is None:
        raise ValueError("请选择有效模板")
    fallback = fallback if fallback in templates else SIMPLE_TEMPLATE
    default_kind = templates.get(fallback, {}).get("structure", {}).get("kind", "reply")
    kind = preferred.get("structure", {}).get("kind", default_kind) if preferred and not batch else default_kind
    applicant = (latest_applicant_reply(topic, history)
                 if kind == "reply" and not resolution and not supplement else None)
    # Keep the original resolution intact for fingerprint and authority checks.
    # Only public clauses can select a subject or establish a payment record.
    public_opinions = committee_writing.public_opinions(opinions)
    scoped_opinions, scoped_resolution = public_opinions, resolution
    if opinions and (resolution or opinions).get("decision") in ("通过", "有条件通过"):
        scoped_opinions = {**opinions, "items": _voting_notes(opinions, "通过")}
    if resolution:
        scoped_resolution = {**resolution, "note": committee_writing.public_text(str(resolution.get("note") or ""))}
    basis = draft_situations.build(
        topic_tags(topic), resolution=scoped_resolution, opinions=scoped_opinions, kind=kind, supplement=supplement,
        matter=matter, outcome=outcome, applicant_reply=applicant, initial_review=initial_review)
    phase = (resolution or {}).get("weekly_phase")
    if phase:
        stage = basis["project_stage"]["id"]
        if ((stage != "unknown" and not _same_phase(stage, phase)) or
                len(draft_situations.stage_tags(topic_tags(topic))) > 1):
            raise DraftNeedsConfirmation("论坛项目阶段已变化，请核对周纪要后再起草")
        if stage == "unknown" and phase in draft_situations.STAGES:
            basis["project_stage"] = dict(id=phase, label=draft_situations.STAGES[phase], source="委员会周纪要")
        if phase == "in_progress" and resolution["decision"] == "反馈":
            if basis["request"]["ids"] == ["unknown"]:
                basis["request"] = dict(ids=["progress"], label="项目跟进", source="委员会周纪要")
            if basis["request"]["ids"] in (["progress"], ["technical"], ["process"]):
                basis["conclusion"] = dict(id="follow_up", label="进展反馈", source="委员会周纪要")
        elif phase != "in_progress" and basis["request"]["ids"] == ["unknown"]:
            basis["request"] = dict(ids=["application"], label="立项申请", source="委员会周纪要")
    reason = ""
    warnings = []
    decision = (resolution or {}).get("decision")
    if decision == pending_timeout.DECISION:
        try:
            pending_timeout.verify_topic(topic, resolution)
        except ValueError as exc:
            raise DraftNeedsConfirmation(str(exc)) from exc
    elif requested == pending_timeout.TEMPLATE:
        raise DraftNeedsConfirmation("请先在 Pending 周纪要中确认因超时关停")
    if draft_situations.structured(resolution):
        if (decision in draft_situations.EXECUTION or decision in _REPORTS or resolution.get("review_scene")) and (
                basis["project_stage"]["id"] not in ("in_progress", "unknown")):
            raise DraftNeedsConfirmation("执行决议与当前项目阶段不一致，请核对后再起草")
        choice = _recorded_inputs(templates, basis, meeting_template, meeting_reason, requested, batch)
        if resolution.get("review_scene") and resolution.get("request_floor"):
            from .execution_signals import applicant_text, request_digest

            floor = str(resolution["request_floor"])
            posts = (topic.get("post_stream") or {}).get("posts") or []
            author = next((p.get("username") for p in posts if str(p.get("post_number")) == "1"), None)
            record = next((p for p in posts if str(p.get("post_number")) == floor), None)
            if record and (record.get("deleted_at") or record.get("post_type", 1) != 1
                           or author and (record.get("username") or "").casefold() != author.casefold()):
                raise DraftNeedsConfirmation("已关联的申请人楼层已删除或作者不一致，请核对本次诉求")
            text = applicant_text(record) if record and author else ""
            expected = resolution.get("request_hash")
            if expected and (not text or request_digest(text) != expected):
                raise DraftNeedsConfirmation("申请人指定楼层已变化或无法核实，请重新同步并确认评审依据")
            if text:
                choice["applicant_reply"] = {"floor": floor, "text": text[:1800]}
            else:
                choice["warnings"].append("未能读取申请人指定楼层，只使用本次已确认的纪要")
        return choice
    payment_template = (requested in {first_payment.NAME, first_payment.GENERAL_NAME}
                        or (preferred or {}).get("role_template", {}).get("matter") == "payment")
    if kind == "reply" and decision not in ("完成", "关闭") and (not requested or automatic or payment_template):
        notes = [(scoped_resolution or {}).get("note", ""), "" if manual_payment else supplement,
                 *(row["note"] for row in (public_opinions or {}).get("items", []))]
        payment = first_payment.facts(notes, required=requested == first_payment.NAME and not batch,
                                      manual=manual_payment)
        if requested != first_payment.NAME:
            later_payment = first_payment.later_facts(notes, required=not payment and payment_template and not batch)
            if payment and later_payment:
                raise first_payment.FirstPaymentError("本轮材料含多笔不同期次的打款，请单独提供要通知的那一笔。")
            payment = payment or later_payment
        if payment:
            if (len((opinions or {}).get("votes", {})) > 1 and not resolution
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
    if not resolution and opinions and any(vote in execution_decisions.BALLOTS for vote in opinions["votes"]):
        raise DraftNeedsConfirmation("在研项目表态尚无对应的正式执行决议，请先在周纪要核对评审事项和拨款范围。")
    subjects = basis["request"]["ids"]
    execution_review = ((opinions or {}).get("confirmed_majority") and opinions["decision"] == "通过" and
                        any(key in subjects for key in ("milestone", "payment", "funding", "completion", "closure"))
                        and not basis["request"].get("floor"))
    if kind == "reply" and initial_review and not resolution and not execution_review:
        if not opinions:
            raise DraftNeedsConfirmation("尚无明确的初次立项评审结论，请先在上会项目登记委员表态。")
        outcomes = {value: draft_situations.MEETING_OUTCOMES[value] for value in meeting_agenda.PRIMARY_OPINIONS}
        confirmed = opinions["decision"] if opinions["confirmed_majority"] else ""
        if confirmed and outcome and outcomes[confirmed] != outcome:
            raise DraftNeedsConfirmation("手选结论与委员会立项评审多数意见不一致，请核对。")
        selected = next((value for value, key in outcomes.items() if key == outcome), "")
        if not confirmed:
            if batch or not selected or not confirm_formal_review:
                raise CommitteeReviewConfirmation(opinions)
            confirmed = selected

        agreed = outcomes[confirmed]
        votes = _voting_notes(opinions, confirmed)
        if not (any(row["note"].strip() for row in votes)
                or confirm_formal_review and committee_writing.public_text(supplement).strip()):
            raise DraftNeedsConfirmation("本轮结论缺少可公开的理由，请补充同方向委员的具体意见或在周纪要中确认。")
        # The new leaning options affect the tally only. Old instructions belong to old votes.
        wording = ""
        if confirmed == "拒绝" and sum(row["decision"] == "拒绝 · 可重提" for row in votes) >= 2:
            wording = "拒绝 · 可重提"
        elif confirmed == "待定" and any(row["decision"] == "待定 · 需补证" for row in votes):
            wording = "待定 · 需补证"
        name = (approval_template(opinions=opinions, supplement=supplement, requested=requested)
                if agreed == "approved" else APPLICATION_TEMPLATES[agreed])
        if (requested in APPLICATION_TEMPLATES.values() and requested != name
                and not (agreed == "approved" and requested in APPROVAL_TEMPLATES)):
            raise DraftNeedsConfirmation(f"手选模板与立项评审结论不一致，本轮对应「{name}」。")
        source = "上会项目的委员会初次正式评审"
        basis["request"] = {"ids": ["application"], "label": "立项申请", "source": source}
        basis["conclusion"] = {"id": agreed, "label": draft_situations.OUTCOMES[agreed],
                               "source": source, "detail": wording or confirmed}
        basis["matched_clauses"] = [{"ids": ["application"], "outcome": agreed, "source": source, "text": row["note"][:240]}
                                    for row in votes if row["note"]]
        return {"template": name, "draft_situation": basis, "applicant_reply": None,
                "reason": source + " · " + name, "warnings": warnings, "formal_review": True,
                "formal_decision": confirmed, "formal_wording": wording}
    application = subjects == ["application"] or (subjects == ["unknown"] and (
        initial_review or requested in APPROVAL_TEMPLATES and draft_situations.is_proposal_status_subject(basis)))
    approved = (application and basis["conclusion"]["id"] == "approved"
                and (bool(resolution) or not opinions or opinions["confirmed_majority"]))
    if requested in APPROVAL_TEMPLATES and not approved:
        if not batch:
            raise DraftNeedsConfirmation("本次事项或决议不属于立项通过，请核对模板。")
        warnings.append("立项通过模板与本项材料不符，按本项重新匹配")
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
        subjects = basis["request"]["ids"]
        if (resolution and application
                and basis["conclusion"]["id"] in {"approved", "deferred", "rejected"}):
            key = basis["conclusion"]["id"]
            if APPLICATION_TEMPLATES[key] in templates:
                name, reason, warnings = APPLICATION_TEMPLATES[key], "按纪要确认的立项评审结论匹配", []
        if basis["conclusion"]["id"] == "itemized":
            name, reason, warnings = SIMPLE_TEMPLATE, "按原句分别整理各事项的结论", []
        if not choice and len(subjects) == 1 and name in (SIMPLE_TEMPLATE, *DECISION_TEMPLATES.values()):
            candidate = SCENE_TEMPLATES.get(subjects[0])
            if candidate in templates and (name != DECISION_TEMPLATES["关闭"]):
                name, reason, warnings = candidate, "按本轮事项匹配专用模板", []
    if approved and (name in APPROVAL_TEMPLATES or
                     (preferred is None and (opinions or {}).get("confirmed_majority"))):
        selected = approval_template(resolution=resolution, opinions=opinions, supplement=supplement, requested=requested)
        if selected in templates:
            name = selected
            reason = "按立项决议和已记录的资助范围匹配「" + name + "」"
    if name not in templates:
        raise ValueError("所需模板及简洁决议通知模板均不可用")
    needs_review = (opinions and opinions["votes"] and not opinions["confirmed_majority"] and not resolution
                    or basis["conclusion"]["id"] == "itemized"
                    or basis["conclusion"]["id"] == "unknown" and (opinions or resolution))
    if needs_review:
        warnings.append("本轮结论或事项待确认，请先核对原句")
    return {"template": name, "draft_situation": basis, "applicant_reply": applicant,
            "needs_review": bool(needs_review),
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
                        opinions_by_topic: dict | None = None, requested_template: str = "", pre_review_topics=(),
                        notice_format: str = "") -> dict:
    items = []
    # A unified week can span several source meetings. Filter in place so that
    # every fingerprint still refers to the original, unfiltered resolution.
    indices = set(meeting["only_indices"]) if "only_indices" in meeting else None
    for index, resolution in enumerate(meeting.get("resolutions") or []):
        if indices is not None and index not in indices:
            continue
        topic_id = _topic_id(resolution.get("main_post_url"))
        if meeting.get("automatic") and "only_topics" in meeting and topic_id not in meeting["only_topics"]:
            continue
        item = _new_item(meeting, index, resolution)
        if settlement.applicable(resolution):
            resolution = output_resolution(resolution, notice_format, template=requested_template,
                                           minutes_batch=meeting.get("minutes_batch", False))
            item["notice_format"] = resolution["notice_format"]
        minutes_phase = meeting.get("minutes_phases", {}).get(index, "")
        if meeting.get("minutes_batch") and minutes_phase and not resolution.get("weekly_phase"):
            resolution = {**resolution, "weekly_phase": minutes_phase}
        if meeting.get("automatic") and topic_id in meeting.get("manual_topics", []):
            item.update(topic_id=topic_id, action="skip", status="skipped",
                        match_reason="同周已有人工纪要，请按人工纪要核对后起草")
            items.append(item)
            continue
        if meeting.get("automatic") and topic_id in meeting.get("drafted_topics", []):
            item.update(topic_id=topic_id, action="skip", status="skipped",
                        match_reason="本周已有回复或草稿，请从审阅队列核对")
            items.append(item)
            continue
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
        if template not in templates and not draft_situations.structured(resolution):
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
            aligned = (item["decision"] == opinions["decision"]
                       or (item["decision"], opinions["decision"]) in {
                           ("有条件通过","通过"), ("关闭","拒绝"), ("完成","通过"),
                           ("通过评审","通过"), ("未通过评审","拒绝"), ("同意拨款","通过"), (COMBINED,"通过")}
                       or item["decision"] in ("反馈", "提醒更新", INTERIM))
            if opinions["conflict"] or (opinions["decision"] and not aligned):
                item["warnings"].append("会前表态与纪要有分歧，正式结论以本议项纪要为准")
        history = reply_history(topic, committee_members or set())
        try:
            choice = resolve_draft_inputs(
                templates, topic, history, role_author=role_author, batch=True, fallback=template,
                resolution=resolution, opinions=opinions, minutes_batch=meeting.get("minutes_batch", False),
                minutes_phase=minutes_phase,
                initial_review=initial_review_topic(topic, topic_id in pre_review_topics),
                requested=requested_template or (role_reply_templates.AUTO_TEMPLATE if role_author else ""))
        except (first_payment.FirstPaymentError, DraftNeedsConfirmation) as exc:
            item.update(action="blocked", status="blocked", error=str(exc))
            items.append(item)
            continue
        template = item["template"] = choice["template"]
        item["draft_situation"] = choice["draft_situation"]
        item["warnings"].extend(choice["warnings"])
        item["needs_review"] = choice.get("needs_review", False)
        item["match_evidence"] = choice["draft_situation"]["matched_clauses"]
        if choice["reason"]:
            item["match_reason"] = choice["reason"]
        if committee_members is not None:
            item["reply_history"] = history
        if "tags" not in topic:
            item["warnings"].append("主帖未返回当前标签；已保留空标签快照")
        item["selected"] = not item["needs_review"]
        if draft_guard:
            try:
                guard = draft_guard(topic_id, template)
                item["selected"] = item["selected"] and bool(guard.get("selected", True))
                if guard.get("blocked"):
                    item.update(action="blocked", status="blocked", error=guard["blocked"], selected=False)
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
                        requested_template: str = role_reply_templates.AUTO_TEMPLATE,
                        pre_review_topics=(), records_by_topic=None) -> dict:
    items = []
    for topic_id, opinions in opinions_by_topic.items():
        item = _new_item({}, 0, {"project": f"#{topic_id}", "main_post_url": f"https://talk.nervos.org/t/{topic_id}"})
        item.update(topic_id=topic_id, committee_opinions=opinions,
                    decision=opinions["decision"] or ("意见待协调" if opinions["conflict"] else "仅具体意见"))
        items.append(item)
        if opinions["items"] and all(row.get("origin_week") for row in opinions["items"]):
            item.update(action="skip", status="skipped", match_reason="本周沿用此前评审，避免重复起草")
            continue
        try:
            topic = topic_loader(topic_id)
        except Exception as exc:
            item["error"] = f"无法读取主帖：{type(exc).__name__}"
            continue
        try:
            item["title"] = str(topic.get("title") or item["project"])
            item["current_tags"] = topic_tags(topic)
            notes = [row["note"] for row in opinions["items"] if row["note"]]
            if (opinions["decision"] == "暂无沟通" and opinions["confirmed_majority"] or
                    notes and not (opinions["decision"] or opinions["conflict"]) and all(NO_REPLY.search(n) for n in notes)):
                item.update(action="skip", status="skipped", match_reason="已登记的具体意见均说明本轮无需回复")
                continue
            history = reply_history(topic, committee_members or set())
            record = opinion_record(opinions, (records_by_topic or {}).get(topic_id))
            resolution = record[0]["resolutions"][record[1]] if record else None
            choice = resolve_draft_inputs(
                templates, topic, history, requested=requested_template, role_author=role_author,
                opinions=committee_writing.public_opinions(opinions), resolution=resolution,
                batch=True, initial_review=initial_review_topic(topic, topic_id in pre_review_topics))
            template = choice["template"]
            guard = draft_guard(topic_id, template)
        except ValueError as exc:
            item["error"] = str(exc)
            item["status"] = "needs_review"
            continue
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            item.update(status="needs_review", error=f"本项评审材料或模板不完整，请单独核对（{type(exc).__name__}）")
            continue
        item.update(action="generate", status="pending", template=template, draft_situation=choice["draft_situation"],
                    match_reason=choice["reason"] or "按已保存的会前意见起草，等候人工审阅",
                    selected=guard["selected"] and not choice.get("needs_review", False),
                    needs_review=choice.get("needs_review", False),
                    match_evidence=choice["draft_situation"]["matched_clauses"],
                    requires_confirmation=guard["requires_confirmation"],
                    warnings=[*choice["warnings"], *guard["warnings"]], reply_history=history)
        if opinions["conflict"] and not choice.get("formal_review"):
            item["warnings"].append("委员表态有分歧，采用中性表述，留待委员会确认")
    return {"kind": "committee_opinions", "week": week, **_plan_summary(items)}
