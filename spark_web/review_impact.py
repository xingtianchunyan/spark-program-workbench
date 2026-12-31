"""Conservative comparisons of applicant evidence, separate from raw post hashes."""
import re
from .storage import checksum

# Keep currency, percentages tied to delivery, links and milestone numbers.
# Only explicit payment clauses may omit an amount in a delivery-only view.
_PRICE = re.compile(r"(?<![a-z0-9_./])(?:[$＄]\s*)?\d[\d,，]*(?:\.\d+)?(?=\s*(?:CKB|USD[TIC]?|美元|美金)(?![a-z0-9_]))", re.I)
_PAY = re.compile(r"请款|拨付|拨款|付款|尾款|发放|申请支付|款项|payment|payout|disburs", re.I)


def delivery(text):
    def mask(m):
        start = max(text.rfind(c, 0, m.start()) for c in "。；;!?\n")
        clause = text[start+1:m.start()]
        if "://" in clause or not _PAY.search(clause):
            return m.group()
        return "<payment amount>"
    return checksum(" ".join(_PRICE.sub(mask, text).split()))


def overview(events):
    return {str(e["floor"]): dict(
        delivery=e.get("delivery_digest"),
        report=(e.get("report_kind") == "report" and not e.get("flags")
                and not e.get("explicit_material") and (not e.get("supplement") or e.get("routine_heading", False))),
        payment="payment" in e.get("flags", ()))
        for e in events if e.get("applicant") and not e.get("courtesy")}


def requires_review(info, impact, changed):
    """Unknown changes stay reviewable. A routine report never retargets a vote."""
    previous = info.get("execution_impact", {})
    for floor in changed:
        key = str(floor)
        before = previous.get(key, {})
        after = impact.get(key, {})
        if not before and key not in info.get("execution_materials", {}) and after.get("report"):
            continue
        if (before.get("payment") and after.get("payment") and before.get("delivery")
                and before["delivery"] == after.get("delivery")
                and info.get("execution_scene") in ("milestone", "final")
                and not any(b.get("budget") for b in info.get("execution_ballots", {}).values())):
            continue
        return True
    return False
