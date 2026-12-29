"""Compute scan coverage, without resolving or publishing overlapping legacy reports."""
from __future__ import annotations

import json

from .review_publication import reply_coordinates
from .storage import checksum, weekly_span
from .workflow_input import WorkflowInputError


def revision(post):
    return checksum([post.get(k) for k in ("id", "post_number", "username", "cooked", "updated_at")])


def _groups(jobs):
    group, end = [], 0
    for job in sorted(jobs, key=lambda j: (j["first"], j["last"])):
        if job["first"] > end and group:
            yield group
            group = []
        group.append(job)
        end = max(end, job["last"])
    if group:
        yield group


def _has_text(value):
    # Some legacy summaries are bilingual objects or arrays. Preserve the
    # structure verbatim. This is not permission to publish these fields.
    if isinstance(value, dict):
        return any(_has_text(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_text(v) for v in value)
    return isinstance(value, str) and bool(value.strip())


def _legacy_source(topic, job):
    # Never turn a date interval or a cumulative summary into a single-floor
    # payload. The historical key establishes coverage, not publication rights.
    if (job["status"] != "ready" or job["step_status"] != "pending" or job["attempt_count"] != 0
            or job["checksum"] or job["verified_at"] or job["has_receipt"] or job["step_error"]):
        return False
    try:
        payload = json.loads(job["payload_json"])
        key = f"posts-{job['first']}-{job['last']}"
        return (json.loads(job["remote_ids_json"]) == []
                and isinstance(payload, dict) and str(payload.get("topic_id")) == topic
                and payload.get("update_key") == key and not payload.get("source_revision")
                and job["idempotency_key"] == f"nervos:{topic}:weekly:{key}:v1"
                and str(payload.get("post_number")) == str(job["last"])
                and _has_text(payload.get("progress"))
                and isinstance(payload.get("source_url"), str)
                and reply_coordinates(payload["source_url"]) == (topic, job["last"]))
    except (TypeError, ValueError):
        return False


def pending_floors(topic, cursor, posts, jobs):
    """Return unclaimed floors and manual-review groups. Do all checks before extraction."""
    ordered = sorted(posts)
    for wanted, actual in enumerate(ordered, max(1, cursor) + 1):
        if wanted != actual:
            raise WorkflowInputError(f"缺少第 {wanted} 楼，周报未越过该楼")
    covered, review = set(), []
    for group in _groups(jobs):
        start = group[0]["first"]
        end = max(row["last"] for row in group)
        if end <= cursor:
            continue
        if len(group) > 1:
            # v2 used cumulative ranges starting at the same unconfirmed
            # floor. Partial intersections, aliases and receipts stay blocked.
            if (start <= max(cursor, 1) or any(row["first"] != start for row in group)
                    or len({row["last"] for row in group}) != len(group)
                    or not all(_legacy_source(topic, row) for row in group)):
                raise WorkflowInputError("历史周报范围、来源或回执有冲突，请核对原作业")
            review.append(dict(topic_id=topic, first=start, last=end, jobs=len(group)))
        if end not in posts:
            raise WorkflowInputError(f"历史周报缺少第 {end} 楼，请核对原作业")
        # ordered is contiguous from cursor+1 through end. No allocation for
        # an untrusted large range until that floor has actually been seen.
        covered.update(range(max(start, cursor + 1), end + 1))
        if len(group) == 1:
            job = group[0]
            if job["status"] in {"ignored", "needs_input"}:
                continue
            payload = json.loads(job["payload_json"])
            if (str(payload.get("topic_id")) != topic or
                    job["idempotency_key"] != f"nervos:{topic}:weekly:{payload.get('update_key')}:v1"):
                raise WorkflowInputError("周报作业与原始来源不符，请核对")
            if payload.get("source_revision") and payload["source_revision"] != revision(posts[end]):
                raise WorkflowInputError(f"第 {end} 楼在提取后已修改，请核对原作业")
    return [floor for floor in ordered if floor not in covered], review


def mark_overlaps(jobs):
    """Keep original cards and evidence visible. No persistent status changes."""
    topics = {}
    for job in jobs:
        if job.get("workflow") != "weekly":
            continue
        topic = str(job["topic_id"])
        try:
            first, last = weekly_span(job["idempotency_key"].removeprefix(
                f"nervos:{topic}:weekly:").removesuffix(":v1"))
        except (ValueError, KeyError):
            continue
        topics.setdefault(topic, []).append(dict(first=first, last=last, card=job))
    for rows in topics.values():
        for group in _groups(rows):
            if len(group) > 1:
                for row in group:
                    row["card"]["weekly_overlap"] = True
