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
