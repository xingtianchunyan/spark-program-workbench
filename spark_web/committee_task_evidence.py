"""Small, read-only evidence for v1 homepage rows. Never start a topic refresh."""
from __future__ import annotations

import json

from . import committee_contract, legacy, pending_timeout, project_focus, review_calendar


def _materials(conn, targets):
    """Fetch only the referenced public excerpts and round markers in bounded queries."""
    # A saved excerpt belongs to a particular revision. After a restart it
    # must not silently supply a newer revision to an old minutes entry.
    for start in range(0, len(targets), 200):
        batch = targets[start:start + 200]
        placeholders = ",".join(["(?,?)"] * len(batch))
        query = f"""WITH wanted(topic,owner) AS (VALUES {placeholders})
            SELECT w.topic,w.owner,a.bucket,
                   json_extract(a.data,'$.number'),json_extract(a.data,'$.floor'),
                   json_extract(a.data,'$.body'),json_extract(a.data,'$.latest_hash'),
                   json_extract(a.data,'$.applicant_materials'),json_extract(a.data,'$.execution_materials'),
                   json_extract(p.value,'$.floor'),json_extract(p.value,'$.body_hash'),
                   json_extract(p.value,'$.latest_hash'),substr(json_extract(p.value,'$.body'),1,900),
                   substr(json_extract(p.value,'$.update'),1,900),q.value
            FROM wanted w
            LEFT JOIN agenda_rounds a ON a.topic_id=w.topic AND a.week=w.owner
            LEFT JOIN meta p ON p.key='panel_posts:'||w.topic
            LEFT JOIN meta q ON q.key=?||w.topic AND a.bucket='pending'"""
        params = [value for pair in batch for value in pair]
        for row in conn.execute(query, [*params, pending_timeout._PREFIX]):
            (topic, owner, bucket, number, floor, body_hash, latest_hash, applicant, execution,
             saved_floor, saved_body, saved_hash, body, update, pending) = row
            saved = {}
            if (bucket and (not floor or floor == saved_floor) and (not body_hash or body_hash == saved_body)
                    and (not latest_hash or latest_hash == saved_hash)):
                if body:
                    saved[1] = body
                if saved_floor and update:
                    saved[saved_floor] = update
            marks = execution if bucket == "in_progress" else applicant
            yield (owner, topic), dict(bucket=bucket, number=number, floor=floor, saved=saved,
                                       marks=json.loads(marks) if marks else None,
                                       pending=json.loads(pending) if pending else {})


def _execution(context, posts, original):
    # Share the detail allowlist and scene selection. A multi-post request_summary
    # and the latest reply are both unsafe substitutes for a single request floor.
    ctx = committee_contract._execution(context) or {}
    code, _ = project_focus._execution({}, ctx)
    floor = ctx.get("request_floor")
    excerpt = ctx.get("primary_summary")
    matters = []
    for item in ctx.get("review_items", ()):
        for kind, status in item["matters"].items():
            if status == "handled":
                continue
            source = item["floor"]
            text = item["summary"] or posts.get(source)
            matters.append(dict(kind=kind, status=status, floor=source,
                                excerpt=project_focus._brief(text) if source else "",
                                origin_floor=item["origin_floor"], review_reply_floor=item["review_reply_floor"],
                                funding_reply_floor=item["funding_reply_floor"]))
    # A quiet continuation can have no new request. Keep the original reference
    # only for progress, never assign an unrelated post to an undated request.
    if (not floor and not matters and code == "progress" and not context.get("request_floor")
            and not context.get("payment_requested") and not context.get("primary_summary")):
        floor = original
    return code, floor, excerpt or posts.get(floor), matters


def _focus(info, card, visible, record, snapshot, current):
    bucket = card.get("bucket") or record.get("phase") or info.get("bucket")
    marks = info.get("marks")
    floor = project_focus._floor(info.get("floor") or card.get("floor") or record.get("current_floor"))
    if marks is not None:
        # The round's material map already omits courtesy posts.
        floor = max(filter(None, map(project_focus._floor, marks)), default=None)
    posts = dict(info.get("saved", {}))
    if current and not card.get("cached_only"):
        posts.update({r["floor"]: r["text"] for r in snapshot if r.get("floor") and r.get("text")})
        latest = project_focus._floor(visible.get("latest_op_floor"))
        if latest and visible.get("latest_op_content"):
            posts.setdefault(latest, visible["latest_op_content"])
    stale = bool(card.get("stale") or visible.get("stale") or card.get("cached_only"))
    matters = []
    if bucket == "in_progress":
        context = card.get("execution") or record.get("execution") or visible.get("execution") or {}
        code, floor, text, matters = _execution(context, posts, floor)
    elif bucket == "pending":
        code = "supplement"
        pending = info.get("pending", {}) if current else {}
        question = pending.get("last_question") or {}
        asked = project_focus._floor(question.get("floor") or pending.get("request_floor"))
        if floor and floor > (asked or 1):
            text = posts.get(floor)
        else:
            floor, text = asked, question.get("text")
    else:
        code, floor, text = "proposal", 1, posts.get(1)
    return dict(code=code, stale=stale, floor=floor,
                excerpt=project_focus._brief(text) if floor else "", matters=matters)


def _payment_checks(tasks, index, records):
    """A published review closes the ballot, but may leave a separate funding request open."""
    existing = {(row["week"], row["topic_id"], row["number"])
                for row in tasks["followup"] if row["kind"] == "vote"}
    for (owner, topic), card in index.items():
        number = project_focus._floor(card.get("number"))
        if (not number or not card.get("closed") or card.get("archived") or card.get("bucket") != "in_progress"
                or (owner, topic, number) in existing):
            continue
        record = records.get((owner, topic), {})
        context = card.get("execution") or {}
        if (record.get("terminal_stage") or record.get("continuation_week") or context.get("terminal")
                or not any((item.get("matters") or {}).get("payment") == "open"
                           for item in context.get("review_items") or ())):
            continue
        commented = any(o.get("username") == committee_contract.LIAISON and o.get("note")
                        for o in record.get("opinions", ()))
        tasks["followup"].append(dict(
            topic_id=topic, week=owner, number=number, title=card["title"], kind="vote",
            status="请款待核对", next="本轮表决已关闭，请核对尚未处理的请款", followup_kind="payment",
            vote_state="commented" if commented else "none",
            inherited=bool(card.get("inherited")), followup_deferred=False, missing=[], comment_only=[]))


def enrich(tasks, *, cards, visible, week, conn, records, member=None):
    """Decorate ballot rows and retain read-only funding checks for the liaison."""
    index = {(c.get("review_week") or week, c["topic_id"]): c for c in cards}
    if not isinstance(records, dict):
        records = {(r["week"], r["topic_id"]): r for r in records}
    if member == committee_contract.LIAISON:
        _payment_checks(tasks, index, records)
    rows = [row for group in tasks.values() for row in group if row["kind"] == "vote"]
    if not rows:
        return
    targets = list(dict.fromkeys((r["topic_id"], r["week"]) for r in rows))
    source = dict(_materials(conn, targets))
    snapshots = legacy.applicant_snapshot()
    links = (review_calendar.get(conn, review_calendar.LINKS + week)
             if any(owner != week for _, owner in targets) else {})
    for row in rows:
        owner, topic = key = row["week"], row["topic_id"]
        card = index.get(key, {})
        record, info = records.get(key, {}), source[key]
        number = project_focus._floor(row.get("number"))
        current = bool(card) and project_focus._floor(card.get("number")) == number
        if number and info.get("number") and number != info["number"]:
            # The previous minutes entry does not own this week's restarted ballot.
            info, current = dict(bucket=info["bucket"]), False
        if number and record.get("round_number") and number != project_focus._floor(record["round_number"]):
            record = {}
        live = visible.get(topic, {}) if current else {}
        row["material_week"] = week if current else owner
        row["continuation"] = ""
        if owner != week:
            row["continuation"] = f"继续核对 {owner} 周的原评审材料" if current else f"核对 {owner} 周的原记录"
            link = links.get(topic, {})
            if current and (card.get("cached_only") or link.get("week") == owner and link.get("cached_only")):
                card = dict(card, cached_only=True)
                row["continuation"] += "，本周尚未同步新材料"
        elif card.get("previous_week"):
            row["continuation"] = f"与 {card['previous_week']} 周分开核对"
        row["focus"] = _focus(info, card if current else {}, live, record, snapshots.get(topic, ()), current)
        if row.get("followup_kind") == "payment":
            # The main request can be a higher-priority review on another floor.
            for matter in row["focus"]["matters"]:
                if matter["kind"] == "payment" and matter["status"] == "open":
                    row["focus"].update(floor=matter["floor"], excerpt=matter["excerpt"])
                    break
