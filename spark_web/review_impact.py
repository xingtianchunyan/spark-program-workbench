"""Conservative comparisons of applicant evidence, separate from raw post hashes."""
import re
from . import request_language
from .storage import checksum

# Keep currency, percentages, URLs and milestone numbers in the comparison.
# A payment *mention* (test transfer, past receipt, etc.) is not a request.
_UNIT = r"(?:CKB|USD[TIC]?|美元|美金)"
_PRICE = re.compile(
    rf"(?<![a-z0-9_./])(?P<prefix>(?:[$＄]|{_UNIT})\s*)?"
    rf"(?P<number>\d+(?:[,，]\d{{3}})*(?:\.\d+)?)"
    rf"(?(prefix)(?![\d,，.]\d)|\s*{_UNIT})(?![a-z0-9_])", re.I)
_ASK = re.compile(
    r"(?:@[\w.-]+\s+)?(?:"
    r"(?:我(?:们)?|本次|现)?(?:请款|(?:申请|请求|恳请|请)(?:委员会)?(?:按原约定)?"
    r"(?:拨付|拨款|付款|发放|支付|放款|尾款))(?:金额)?(?:为|是|[:：])?"
    r"|(?:(?:I|we)\s+(?:(?:am|are)\s+)?)?request(?:ing)?\s+(?:the\s+)?"
    r"(?:(?:remaining|final|milestone|next)\s+){0,2}(?:payment|payout|disbursement)(?:\s+of)?"
    r"|(?:please|kindly)\s+(?:release|disburse)(?:\s+the\s+(?:remaining|final))?)", re.I)
_REVIEW = re.compile(r"(?:请(?:验收|评审)|please review\b)", re.I)
_SEPARATE = re.compile(r"预算|支出|费用|成本|收[到款]|已付|余额|\b(?:budget|costs?|expenses?|received|spent)\b", re.I)


def _requested_number(line):
    """Keep other clauses intact. A separate report paragraph may contain any number of sums."""
    result = None
    offset, review = 0, False
    for separator, clause in request_language.clauses(line):
        offset += len(separator)
        amounts = list(_PRICE.finditer(clause))
        if amounts:
            price = amounts[0]
            before = clause[:price.start()].strip()
            linked = (review and separator in (",", "，") and
                      request_language.coordinated_payment(before) and
                      re.search(r"(?:拨付|发放|支付|拨款|打款|放款|release|disburse)$", before, re.I))
            if _ASK.fullmatch(before) or linked:
                if (result or len(amounts) != 1 or "://" in clause or
                        clause[price.end():].strip() not in ("", ".", "?", "？")):
                    return None
                result = offset + price.start("number"), offset + price.end("number")
            elif not _SEPARATE.search(before):
                return None  # An unattributed second amount may be part of the request.
        review = _REVIEW.match(clause.lstrip())
        offset += len(clause)
    return result


def delivery(text):
    spans = []
    offset = 0
    for line in text.splitlines(keepends=True):
        span = _requested_number(line)
        if span:
            spans.append((offset + span[0], offset + span[1]))
        offset += len(line)
    if len(spans) == 1:
        start, end = spans[0]
        text = text[:start] + "<payment amount>" + text[end:]
    return checksum(" ".join(text.split()))


def overview(events):
    impact = {str(e["floor"]): dict(
        delivery=e.get("delivery_digest"),
        report=(e.get("report_kind") == "report" and not e.get("flags") and not e.get("amendment")
                and not e.get("explicit_material") and (not e.get("supplement") or e.get("routine_heading", False))),
        payment="payment" in e.get("flags", ()))
        for e in events if e.get("applicant") and not e.get("courtesy")}

    for event in events:
        row = impact.get(str(event["floor"]))
        if row and event.get("amendment"):
            row["payment_change"] = sorted(set(event["amendment"]["targets"]) |
                                           ({event["reply_to"]} if event.get("reply_to") else set()))
        if row and event.get("supplement_for") and not event.get("amendment"):
            row["supplement_for"] = str(event["supplement_for"])
    return impact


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
