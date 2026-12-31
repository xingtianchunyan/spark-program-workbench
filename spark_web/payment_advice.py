"""Optional, non-binding amounts on individual payment opinions only."""
import re

from .storage import ReviewConflict

FIELDS = {"suggested_amount", "suggested_currency"}
SCALES = {"CKB": 8, "USD": 2}
_NUMBER = re.compile(r"(0|[1-9][0-9]{0,23}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,7})(?:\.([0-9]{1,8}))?")


def fields(data, row, actor):
    """Return the exact amounts carried by the new revision. Never infer an amount from prose."""
    if "suggested_amount" not in data:
        previous = next((r for r in row["items"] if r["username"] == actor and r.get("suggested_amount")), None)
        if not previous:
            return {}
        if previous["needs_review"] or data["decision"] != "同意拨款":
            raise ReviewConflict("已有建议金额，请刷新后核对金额或明确撤回建议")
        # Legacy clients cannot edit the amount. An unchanged approval may edit its note.
        return {key: previous[key] for key in FIELDS}
    if row["kind"] != "payment":
        raise ValueError("仅独立拨款事项支持建议金额")
    raw, currency = data["suggested_amount"], data["suggested_currency"]
    if not raw and not currency:
        return {}
    if data["decision"] != "同意拨款" or currency not in SCALES:
        raise ValueError("仅同意拨款时可建议金额，请选择 CKB 或 USD")
    match = _NUMBER.fullmatch(raw.replace("，", ","))
    if not match or len(match[2] or "") > SCALES[currency]:
        raise ValueError(f"请填写正数，{currency} 最多 {SCALES[currency]} 位小数")
    integer, fraction = match[1].replace(",", ""), (match[2] or "").rstrip("0")
    if integer == "0" and not fraction:
        raise ValueError("建议金额须大于零，未定请留空")
    amount = integer + ("." + fraction if fraction else "")
    return dict(suggested_amount=amount, suggested_currency=currency)


def summary(valid):
    """Flag disagreement without adding, converting or settling the amounts."""
    approving = [r for r in valid if r["decision"] == "同意拨款"]
    specified = [(r["suggested_amount"], r["suggested_currency"]) for r in approving if r.get("suggested_amount")]
    return dict(suggestion_scales=SCALES, suggestion_conflict=len(set(specified)) > 1,
                suggestion_missing=len(approving) - len(specified))
