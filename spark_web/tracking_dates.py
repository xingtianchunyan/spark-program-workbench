"""Date evidence for newly fetched posts and explicit table imports only.

Never rewrite an existing value or upgrade its provenance based on a matching
date. An estimate is disposable display metadata, not a deadline or a start.
"""
from __future__ import annotations

import calendar
import datetime as dt
import re

BEIJING = dt.timezone(dt.timedelta(hours=8))
FIELDS = ("start_date", "planned_completion", "actual_completion")


def date_string(value) -> str:
    raw = str(value or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d|$)", raw):
        return ""
    try:
        stamp = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if stamp.tzinfo:
            stamp = stamp.astimezone(BEIJING)
        return stamp.date().isoformat()
    except (ValueError, OverflowError):
        return ""


def _fill(row: dict, field: str, value: str, **source) -> None:
    row.setdefault(field, "")
    if row[field] or not value:
        return
    earliest = date_string(row.get("proposal_date"))
    if earliest and value < earliest:
        return
    if field == "actual_completion" and row.get("current_status") != "Completion":
        return
    if field == "start_date":
        if any(row.get(other) and date_string(row[other]) < value for other in FIELDS[1:]):
            return
    elif row.get("start_date"):
        start = date_string(row["start_date"])
        if not start or value < start:
            return
    row[field] = value
    row.setdefault("date_sources", {})[field] = {"value": value, **source}


def import_dates(row: dict, values: dict, *, new: bool) -> None:
    for field in FIELDS:
        incoming = date_string(values.get(field))
        if new:
            _fill(row, field, incoming, kind="import")
        # An explicit import may seed a new record. Even a blank on an
        # existing record may be intentional, so subsequent imports only
        # contribute evidence. Preserve conflicting values for review.
        if incoming and row.get(field) != incoming:
            seen = row.setdefault("import_candidates", {}).setdefault(field, [])
            if incoming not in seen:
                seen.append(incoming)
    if row.get("planned_completion") or row.get("current_status") != "In-Progress":
        row.pop("planned_estimate", None)


# Accept one explicit whole-line duration measured from approval. A standalone
# duration, or competing anchors, cannot establish a date.
_DURATION_LABEL = re.compile(r"^(?:duration|timeline|period|周期|工期|时长)\s*[:：-]?\s*", re.I)
_DURATION = re.compile(r"([1-9]\d{0,2})\s*(weeks?|months?)\s+from\s+(?:project\s+)?approval[.。]?"
                       r"|自(?:立项|批准)(?:之日)?起\s*([1-9]\d{0,2})\s*(周|个?月)[.。]?", re.I)


def _estimate(text: str, approval: dict) -> dict | None:
    terms = [_DURATION_LABEL.sub("", line.strip()) for line in text.splitlines()
             if _DURATION_LABEL.match(line.strip())]
    match = _DURATION.fullmatch(terms[0]) if len(terms) == 1 else None
    if not match or approval.get("conditional"):
        return None
    amount = int(match[1] or match[3])
    unit = (match[2] or match[4]).lower()
    anchor = dt.date.fromisoformat(approval["date"])
    try:
        if unit.startswith("week") or unit == "周":
            expected = anchor + dt.timedelta(weeks=amount)
            duration = f"{amount} 周"
        else:
            years, month = divmod(anchor.month - 1 + amount, 12)
            year = anchor.year + years
            day = min(anchor.day, calendar.monthrange(year, month + 1)[1])
            expected = dt.date(year, month + 1, day)
            duration = f"{amount} 个月"
    except (ValueError, OverflowError):
        return None
    return {"anchor": approval["date"], "post_number": approval["post_number"],
            "duration": duration, "value": expected.isoformat()}


def apply_forum_dates(row: dict, proposal: str, *, complete: bool) -> None:
    for field in FIELDS:
        row.setdefault(field, "")
    row.pop("planned_estimate", None)
    if not complete or not row.get("proposal_date"):
        return
    decisions = [e for e in row["stages"] if e.get("post_number") and e["post_number"] > 1]
    if not decisions or decisions[-1]["status"] != row["current_status"]:
        return
    dates = [row["proposal_date"], *(e["date"] for e in decisions)]
    if not all(dates) or dates != sorted(dates):
        return
    # Do not infer across a closed/reopened project or competing rounds.
    if any(e["status"] in {"Closure", "Completion", "Rejection"} for e in decisions[:-1]):
        return
    last = decisions[-1]
    if (last["status"] == "In-Progress" and not row["planned_completion"]
          and sum(e["status"] == "In-Progress" for e in decisions) == 1):
        estimate = _estimate(proposal, last)
        start = date_string(row["start_date"])
        if estimate and (not row["start_date"] or (start and start <= estimate["value"])):
            row["planned_estimate"] = estimate


_REPORT_HEADER = re.compile(r"结项评价\s*/+\s*(?:/\s*)?Final Evaluation\s*\*?\s*(?:完成|结项)日期\s*/\s*"
                            r"Completion Date\s*[:：]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2}日?)", re.I)
_REPORT_BODY = re.compile(r"(\d{4}[-年]\d{1,2}[-月]\d{1,2}日?)\s*(?:获委员会确认完成|委员会确认(?:完成|结项))")


def report_dates(text, posted, proposal):
    """A committee report can document an earlier event. Its timestamp is not that event."""
    plain = text.replace("**", "").strip()
    heading = _REPORT_HEADER.search(plain[:350])
    if not heading or not re.search(r"评价摘要\s*/\s*Evaluation Summary", plain[:550], re.I):
        return []
    from .lifecycle import completion_disputed
    values = []
    for match in [heading, *_REPORT_BODY.finditer(plain)]:
        raw = match[1]
        try:
            value = dt.date(*map(int, re.findall(r"\d+", raw))).isoformat()
        except ValueError:
            value = raw
        values.append(dict(kind="completion_report", field="actual_completion",
                           label="委员会报告所列完成日" if match is heading else "报告正文所述确认日",
                           value=value, summary=" ".join(match[0].split())))
    if (len({item["value"] for item in values}) > 1 or not proposal or not posted or
            completion_disputed(plain) or not date_string(values[0]["value"])
            or not proposal <= values[0]["value"] <= posted):
        for item in values:
            item["conflict"] = True
    return values
