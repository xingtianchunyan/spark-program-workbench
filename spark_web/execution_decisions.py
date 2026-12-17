"""Phase-specific committee decisions and explicit disbursement terms."""
from decimal import Decimal
import re

from .committee_writing import public_text

COMBINED = "通过评审 + 同意拨款"
INTERIM = "待定论"
FUNDING = frozenset(("同意拨款", COMBINED))
_APPROVAL = frozenset(("通过", "有条件通过", "待定", "拒绝"))
_EXECUTION = FUNDING | {"通过评审", "未通过评审", "提醒更新", "暂无沟通", "完成", "关闭", INTERIM}
_PHASES = {
    "in_progress": _EXECUTION,
    "pending": _APPROVAL | {"暂无沟通"},
    "pre_review": _APPROVAL,
    "submitted": _APPROVAL,
    # Imported records without a known phase support either set of final decisions.
    "": (_APPROVAL | _EXECUTION) - {INTERIM},
}
_NUMBER = r"[0-9]{1,9}(?:\.[0-9]{1,2})?"
_PAYMENT = re.compile(rf"(?:(?:\$|USD) *({_NUMBER})|({_NUMBER})(?: *(USD|[%％]))?)", re.I)
REPLY_FIELDS = ("reply_matter", "funding_action", "milestone_id", "reminder_level",
                "notice_format", "closure_scope")
_MATTERS = {
    "通过评审": ("milestone",), COMBINED: ("milestone",),
    "未通过评审": ("milestone", "funding", "completion"),
    "同意拨款": ("funding",), "完成": ("completion",), "提醒更新": ("", "progress"),
}


def reply_options(row):
    """Interpret only explicit choices within a decision. Never infer authority from prose."""
    chosen = {}
    for key in REPLY_FIELDS:
        value = row.get(key, "")
        if not isinstance(value, str):
            raise ValueError("请核对回复选项的格式")
        if value.strip():
            chosen[key] = value.strip()
    if chosen and (row.get("weekly_phase") or row.get("phase")) not in (None, "", "in_progress"):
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
    return {k: v for k, v in reply_options(row).items() if row.get(k, "").strip()}


def reply_options_key(row):
    """Explicit defaults from reopening an older dialog are not new decisions."""
    if not any(row.get(k) for k in REPLY_FIELDS):
        return ()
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
    return decision in _PHASES.get(phase, ())


def check_execution(decision, budget, note):
    if decision in FUNDING:
        if not valid_funding(budget):
            raise ValueError("请明确填写本次拨款比例（大于 0 且不超过 100%）或美元金额，最多两位小数")
    elif budget:
        raise ValueError("仅同意拨款时填写本次拨款比例或金额")
    if decision == "未通过评审" and not public_text(note):
        raise ValueError("请填写未通过评审的公开原因或需补充的材料")


def check_vote(phase, decision, majority):
    """Only an explicit host choice may create a non-voting communication item."""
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
    elif decision == "暂无沟通" and majority in ("", "待定"):
        return
    else:
        expected = "通过" if decision == "有条件通过" else decision
    if not majority:
        raise ValueError("尚未形成多数，请委员确认表态或暂缓本项")
    if expected != majority:
        raise ValueError("决议与多数表态不一致，请先核对或暂缓本项")
