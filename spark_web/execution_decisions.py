"""Phase-specific committee decisions and explicit disbursement terms."""
from decimal import Decimal
import re

from .committee_writing import public_text
from . import settlement, pending_timeout
from .execution_funds import PARTIAL_INPUTS
from .execution_scenes import BALLOTS, COMMUNICATION, SCENES, SETTLEMENT

COMBINED = "通过评审 + 同意拨款"
INTERIM = "待定论"
FUNDING = frozenset(("同意拨款", COMBINED))
_APPROVAL = frozenset(("通过", "有条件通过", "待定", "拒绝"))
_EXECUTION = FUNDING | {"通过评审", "未通过评审", "提醒更新", "暂无沟通", "完成", "关闭", INTERIM}
_PHASES = {
    "in_progress": _EXECUTION,
    "pending": _APPROVAL | {"暂无沟通", pending_timeout.DECISION},
    "pre_review": _APPROVAL,
    "submitted": _APPROVAL,
    # Imported records without a known phase support either set of final decisions.
    "": (_APPROVAL | _EXECUTION) - {INTERIM},
}
_NUMBER = r"[0-9]{1,9}(?:\.[0-9]{1,2})?"
_PAYMENT = re.compile(rf"(?:(?:\$|USD) *({_NUMBER})|({_NUMBER})(?: *(USD|[%％]))?)", re.I)
LEGACY_FIELDS = ("reply_matter", "funding_action", "milestone_id", "reminder_level",
                "notice_format", "closure_scope")
GRANT_FIELDS = ("grant_usd", "grant_ckb", "paid_ckb", "reserved_ckb", "grant_source", "payout_ckb")
DETAIL_FIELDS = ("review_scene", "request_floor", "request_hash", "request_summary", "checklist", "follow_up", "internal_note")
REPLY_FIELDS = LEGACY_FIELDS + GRANT_FIELDS + DETAIL_FIELDS + settlement.FIELDS + PARTIAL_INPUTS + ("resubmission",)
_MATTERS = {
    "通过评审": ("milestone",), COMBINED: ("milestone",),
    "未通过评审": ("milestone", "funding", "completion"),
    "同意拨款": ("funding",), "完成": ("completion",), "提醒更新": ("", "progress"),
}


def reply_options(row):
    """Interpret only explicit choices within a decision. Never infer authority from prose."""
    if row.get("review_scene"):
        return _scene_options(row)
    if any(row.get(k) for k in GRANT_FIELDS + DETAIL_FIELDS + settlement.FIELDS + PARTIAL_INPUTS):
        raise ValueError("请选择本次执行评审事项")
    chosen = {}
    for key in REPLY_FIELDS:
        value = row.get(key, "")
        if not isinstance(value, str):
            raise ValueError("请核对回复选项的格式")
        if value.strip():
            chosen[key] = value.strip()
    phase = row.get("weekly_phase") or row.get("phase")
    if row.get("decision") == pending_timeout.DECISION:
        if phase != "pending" or row.get("budget") or chosen:
            raise ValueError("超时关停仅适用于 Pending 提案，不填写预算、拨款或重提许可")
        return {}
    if "resubmission" in chosen:
        if (row.get("decision") != "拒绝" or phase not in (None, "", "pre_review", "submitted", "pending")
                or len(chosen) != 1 or chosen["resubmission"] not in ("allow", "deny", "unspecified")):
            raise ValueError("请仅在立项拒绝时选择有效的重提许可")
        return chosen
    if chosen and phase not in (None, "", "in_progress"):
        raise ValueError("仅进行中项目可以指定执行回复选项")

    decision = row.get("decision")
    options = {}
    matters = _MATTERS.get(decision, ("",))
    matter = chosen.get("reply_matter", matters[0])
    if matter not in matters:
        raise ValueError("回复事项与本次决议不一致")
    if matter:
        options["reply_matter"] = matter
    if "milestone_id" in chosen:
        number = re.fullmatch(r"[Mm]?([1-9][0-9]{0,3})", chosen["milestone_id"])
        if not number or matter != "milestone":
            raise ValueError("仅里程碑评审可填写期次，请填写 M1 至 M9999")
        options["milestone_id"] = "M" + number[1]

    funding = chosen.get("funding_action", "")
    if decision in FUNDING:
        options["funding_action"] = "approve"
    elif decision in ("通过评审", "未通过评审") and (funding or matter == "funding"):
        if funding not in ("defer", "decline"):
            raise ValueError("请明确选择暂缓拨款或本期不批准，同意拨款须单独确认")
        note = row.get("note")
        if not isinstance(note, str) or not public_text(note):
            raise ValueError("请说明暂缓拨款的复核条件或本期不批准的公开原因")
        options["funding_action"] = funding

    if decision == "提醒更新" and matter != "progress":
        level = chosen.get("reminder_level", "gentle")
        if level not in ("gentle", "strong", "final"):
            raise ValueError("请选择普通提醒、加强提醒或最终通知")
        options["reminder_level"] = level
    if decision in ("完成", "关闭"):
        form = chosen.get("notice_format", "short")
        if form not in ("short", "report"):
            raise ValueError("请选择简短通知或公开报告")
        options["notice_format"] = form
    # Historical closures often do not identify the object. Never assume
    # that ending support also terminated the project.
    if decision == "关闭" and chosen.get("closure_scope") in ("project", "funding"):
        options["closure_scope"] = chosen["closure_scope"]
    if any(options.get(k) != v for k, v in chosen.items() if k != "milestone_id"):
        raise ValueError("回复选项与本次决议不一致，请重新核对")
    return options


def recorded_options(row):
    """Do not backfill default keys into historical snapshots or legacy imports."""
    if row.get("review_scene"):
        return reply_options(row)
    # Clearing a newly recorded choice must not reactivate the older note parser.
    if row.get("decision") == "拒绝" and isinstance(row.get("resubmission"), str) and not row["resubmission"].strip():
        row = dict(row, resubmission="unspecified")
    return {k: v for k, v in reply_options(row).items() if row.get(k, "").strip()}


def reply_options_key(row):
    """Explicit defaults from reopening an older dialog are not new decisions."""
    if not any(row.get(k) for k in REPLY_FIELDS):
        return ()
    if row.get("review_scene"):
        return tuple(sorted(reply_options(row).items()))
    defaults = reply_options({"decision": row.get("decision")})
    return tuple((k, row[k]) for k in REPLY_FIELDS if row.get(k) and row[k] != defaults.get(k))


def valid_funding(budget):
    """Accept an explicit percentage or USD amount. Never extract it from prose."""
    if not isinstance(budget, str):
        return False
    match = _PAYMENT.fullmatch(budget.strip())
    if not match:
        return False
    amount = Decimal(match[1] or match[2])
    return amount > 0 and (match[3] not in ("%", "％") or amount <= 100)


def allowed(phase, decision):
    return decision in _PHASES.get(phase, ()) or (phase == "in_progress" and decision in BALLOTS)


def check_execution(decision, budget, note):
    if decision in BALLOTS and decision not in _EXECUTION:
        raise ValueError("请先选择对应的评审事项")
    if decision in FUNDING:
        if not valid_funding(budget):
            raise ValueError("请明确填写本次拨款比例（大于 0 且不超过 100%）或美元金额，最多两位小数")
    elif budget:
        raise ValueError("仅同意拨款时填写本次拨款比例或金额")
    if decision == "未通过评审" and not public_text(note):
        raise ValueError("请填写未通过评审的公开原因或需补充的材料")


def check_vote(phase, decision, majority, scene=""):
    """Only an explicit host choice may create a non-voting communication item."""
    if scene:
        if phase != "in_progress" or scene not in SCENES:
            raise ValueError("仅进行中项目可选择评审事项")
        if decision == INTERIM and not majority:
            return
        if decision not in SCENES[scene]:
            raise ValueError("决议与评审事项不一致")
        if decision in COMMUNICATION and not majority:
            return
        if not majority or decision != majority:
            raise ValueError("与当前事项的多数意见不一致，请复核或暂缓")
        return
    if majority in BALLOTS:
        raise ValueError("请按当前评审事项确认决议")
    if phase == "in_progress" and decision == "反馈" and majority:
        return  # Compatibility with an installed extension from before v2.27.
    if not allowed(phase, decision):
        raise ValueError("请选择与当前项目阶段相符的决议")
    if phase == "in_progress":
        if decision in ("提醒更新", "暂无沟通"):
            return
        if decision == INTERIM:
            if majority in ("", "待定"):
                return
            raise ValueError("已有明确多数，不能确认为待定论")
        expected = "拒绝" if decision in ("未通过评审", "关闭") else "通过"
    elif decision in ("暂无沟通", pending_timeout.DECISION) and majority in ("", "待定"):
        return
    else:
        expected = "通过" if decision == "有条件通过" else decision
    if not majority:
        raise ValueError("尚未形成多数，请委员确认表态或暂缓本项")
    if expected != majority:
        raise ValueError("决议与多数表态不一致，请先核对或暂缓本项")


def _scene_options(row):
    """Validate the whole decision together. Never mine amounts out of a note."""
    from .execution_funds import calculate
    scene, choice = row["review_scene"], row.get("decision")
    if (row.get("weekly_phase") or row.get("phase") or "in_progress") != "in_progress":
        raise ValueError("仅进行中项目可以使用执行评审")
    if not isinstance(scene, str) or scene not in SCENES or (
            choice != INTERIM and choice not in SCENES[scene]):
        raise ValueError("请选择本次评审事项对应的决议")
    for key in (*REPLY_FIELDS, "note", "budget"):
        if not isinstance(row.get(key, ""), str) or len(row.get(key, "")) > (12000 if key == "checklist" else 5000):
            raise ValueError("请核对评审资料格式与长度")
    requested = {k: row[k].strip() for k in REPLY_FIELDS if row.get(k, "").strip()}
    options = {k: requested[k] for k in DETAIL_FIELDS if k in requested}
    if "request_hash" in options and not re.fullmatch(r"[a-f0-9]{64}", options["request_hash"]):
        raise ValueError("申请记录无效")
    if "request_floor" in options and not re.fullmatch(r"[1-9][0-9]{0,8}", options["request_floor"]):
        raise ValueError("请核对申请楼层")
    if "milestone_id" in requested:
        ident = requested["milestone_id"].upper()
        if scene != "milestone" or not re.fullmatch(r"M?[1-9][0-9]{0,3}", ident):
            raise ValueError("阶段性交付评审可指定 M1 至 M9999")
        options["milestone_id"] = ident if ident.startswith("M") else "M" + ident
    if choice == "提醒更新":
        level = requested.get("reminder_level", "gentle")
        if level not in ("first", "gentle", "strong", "final"):
            raise ValueError("请选择催更类型")
        options["reminder_level"] = level
    if choice in SETTLEMENT or choice.startswith("关停"):
        form = requested.get("notice_format", "short")
        if form not in ("short", "report"):
            raise ValueError("请选择简短通知或正式报告")
        options["notice_format"] = form
    if choice.startswith("关停"):
        options["closure_scope"] = "project"
    note = public_text(row.get("note", ""))
    if (choice.startswith("关停") or choice in ("部分通过并结项", "待补充说明", "回应问题")) and not note:
        raise ValueError("请填写可公开的处理理由、回应或所需补充材料")
    if choice == "肯定与鼓励" and not (note or options.get("checklist") or options.get("request_summary")):
        raise ValueError("请记录值得肯定的具体进展")
    action = {"通过并结项": "all", "部分通过并结项": "approve", "关停并部分拨款": "approve",
              "关停且不再拨款": "stop", "关停项目": "stop", "待补充说明": "defer"}.get(choice, "none")
    if choice == "通过评审" and requested.get("funding_action") == "approve":
        action = "approve"
    if requested.get("funding_action", action) != action:
        raise ValueError("资金处理与本次评审结果不一致")
    options["funding_action"] = action
    if action == "approve":
        if not valid_funding(row.get("budget", "")):
            raise ValueError("请填写占立项总额的比例或本次批准的美元金额")
    elif row.get("budget", "").strip():
        raise ValueError("本项无需填写金额，全部尾款将按立项总量核算")
    if action in ("all", "approve"):
        options.update({k: requested[k] for k in GRANT_FIELDS[:-1] if k in requested})
        options.update({k: requested[k] for k in PARTIAL_INPUTS if k in requested})
        options["payout_ckb"] = calculate(dict(row, **options))
        if requested.get("payout_ckb", options["payout_ckb"]) != options["payout_ckb"]:
            raise ValueError("本次 CKB 数量已变化，请重新核对")
    if choice in SETTLEMENT and any(k in requested for k in settlement.FIELDS):
        options.update({k: requested[k] for k in settlement.FIELDS if k in requested})
        proof = settlement.receipt(dict(row, **options))
        if proof:
            options.update(settlement_tx=proof["tx_hash"], settlement_ckb=proof["amount"])
    if set(requested) - options.keys() or (
            "closure_scope" in requested and requested["closure_scope"] != "project"):
        raise ValueError("评审选项与当前事项不一致，请重新选择")
    return options


def check_record(row):
    """Return a canonical row for a host confirmation, manual edit or import."""
    phase = row.get("weekly_phase") or row.get("phase") or ""
    choice = row.get("decision")
    if not isinstance(choice, str) or not allowed(phase, choice):
        raise ValueError("请选择符合项目阶段的决议")
    if not row.get("review_scene") and phase == "in_progress":
        check_execution(choice, row.get("budget", ""), row.get("note", ""))
    saved = recorded_options(row)
    result = {k: v for k, v in row.items() if k not in REPLY_FIELDS}
    result.update(saved)
    if choice == "部分通过并结项":
        # Check the public instruction at confirmation and again when drafting
        # legacy decisions. Never add inferred timing to the stored snapshot.
        from .completion_prose import correction_required
        correction_required(result)
    return result
