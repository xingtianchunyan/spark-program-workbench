"""Detached decision and closeout comparisons. A public request is never a resolution.

The application owns decision precedence and history. We compare its results and
preserve separate lanes for request candidates, formal conclusions, linked
publication and checked payment outputs. Never infer a final tranche by date.
"""
from collections import defaultdict
from functools import lru_cache

from . import (business_records, evidence_store, execution_signals, forum_intake,
               increment_sources, increment_timeline, increment_views, mcp_access,
               project_lifecycle, review_requests, stage_consistency)
from .storage import checksum


AREAS = ("decisions", "requests", "conclusions", "replies", "linked_replies", "receipts")


def _requests(conn, topic, raw):
    if raw is None:
        return {}
    if str(raw["id"]) != topic:
        raise ValueError("wrong topic for delivery candidate")
    current = forum_intake.read(conn, topic)["posts"]
    stream = raw["post_stream"]
    index = stream["stream"]
    if (index != [p["id"] for p in stream["posts"]] or len(index) != len(current)
            or set(index) != {r["post_id"] for r in current.values()}):
        raise ValueError("incomplete topic for delivery candidate")
    owner = current["1"].get("username", "").casefold()
    if not owner or owner in mcp_access.MEMBERS:
        return {}
    candidates = []
    for row in raw["post_stream"]["posts"]:
        n = row["post_number"]
        post = current[str(n)]
        if str(row["topic_id"]) != topic or row["id"] != post["post_id"]:
            raise ValueError("wrong source for delivery candidate")
        if post.get("username", "").casefold() != owner or post["restricted"]:
            continue
        if checksum(row.get("cooked") or row.get("raw")) != post["digest"]:
            raise ValueError("wrong version for delivery candidate")
        candidates.append(dict(row, username=owner))
    result = {}
    # Include "final" and "final + question" when the real request
    # projector treats them as review. A final payment alone stays separate.
    # These are signals only, including plans or questions requiring review.
    events = execution_signals.observe(candidates, owner, {})["events"]
    projected = {}
    review_requests.project(events, projected, {})
    for event in projected["review_items"]:
        if event["scene"] != "final" or "review" not in event.get("matters", {}):
            continue
        n = int(event["floor"])
        post = current[str(n)]
        ref = evidence_store.source_key("talk", topic, str(post["post_id"]))
        result[checksum([ref, "final"])] = checksum([n, post["revision"], event["matters"]])
    return result


def _one(conn, catalog, topic, raw):
    groups = {k: {} for k in AREAS}
    groups["requests"] = _requests(conn, topic, raw)
    data = catalog.build(topic)
    events = {r["id"]: r for r in data["events"]}
    if len(events) != len(data["events"]):
        raise ValueError("duplicate lifecycle event")
    decisions, terminals = groups["decisions"], set()
    # Retain exact authority, week and version. Only an unambiguous,
    # effective terminal decision can support a linked closeout.
    for row in events.values():
        if row["kind"] in ("decision", "minutes"):
            decisions[checksum([topic, row["id"]])] = checksum(row)
        if row["kind"] in ("proof", "void", "reference", "approval"):
            groups["receipts"][checksum([topic, row["id"]])] = checksum(row)
    for row in events.values():
        if row["kind"] != "decision" or row.get("historical"):
            continue
        if row["source"] == "decision_store":
            matches = [r for m in catalog.meetings if not m.get("automatic")
                       and checksum(m.get("id")) == row["meeting_key"]
                       for r in m.get("resolutions", []) if checksum(r) == row["row_digest"]]
        else:
            matches = [r for r in catalog.active.get(row.get("week"), ())
                       if business_records.meeting_topic(r) == topic
                       and r.get("decision") == row["detail"]
                       and str(business_records.round_number(r.get("round")) or "") == row.get("round", "")]
            if not row.get("actor"):
                continue
        if len(matches) != 1:
            continue
        terminal = stage_consistency._terminal(matches[0])
        if terminal and terminal == data["stage_check"]["decision"]:
            terminals.add(row["id"])
            groups["conclusions"][checksum([topic, row["id"]])] = checksum([terminal, row, matches[0]])
    current = forum_intake.read(conn, topic).get("posts", {})
    for row in events.values():
        if row["kind"] != "reply":
            continue
        source = current.get(str(row.get("floor")), {})
        verified = (not row.get("warning") and not source.get("restricted", True)
                    and source["post_id"] == row.get("post_id")
                    and source["username"].casefold() in mcp_access.MEMBERS)
        key = checksum([topic, row["id"]])
        groups["replies"][key] = checksum([row, verified, source.get("revision")])
        linked = {decision for uid in row["related"] if events[uid]["kind"] == "draft"
                  for decision in events[uid]["related"] if decision in terminals}
        if verified and len(linked) == 1 and not row.get("historical"):
            groups["linked_replies"][key] = checksum([row["id"], sorted(linked), source["revision"]])
    return groups


def outcomes(conn, tracking, board, topics, *, journal=None, sequence=None, at=None, review=None):
    catalog = project_lifecycle.Catalog(conn, tracking=tracking)
    inputs = increment_timeline.dependencies(conn, tracking, board, catalog.meetings)
    result = {area: {} for area in AREAS}
    tracked = {str(r["topic_id"]) for r in tracking["projects"]}
    for key in catalog.topics():
        raw = topics.get(key) if key in tracked else None
        if key in tracked and raw is None:
            raise ValueError("missing public source for tracked project")

        @lru_cache(maxsize=1)
        def build():
            return _one(conn, catalog, key, raw)

        present = set()
        for area in AREAS:
            if journal is None:
                rows = build()[area]
            else:
                state = increment_sources.project(journal, area, key, sequence, at, inputs(key),
                                                  lambda: build()[area])
                if state.status()["business"] != "current":
                    raise ValueError("business comparison incomplete " + area + "/" + key)
                rows = journal.rows(area, key)
            increment_views.merge(result[area], rows)
            if rows:
                present.add(area)
        # A shared topic is not proof of a shared request or final payment.
        # List known gaps separately from technical comparison errors.
        if review is not None and "conclusions" in present:
            for area in ("requests", "linked_replies"):
                if area not in present:
                    review.setdefault("missing_" + area, []).append(key)
    return result


def payments(proofs, outputs, *, journal=None, sequence=None, at=None):
    """Consume only independently checked T35 results. One outpoint, one round."""
    result = {"paid": {}, "unresolved": {}}
    seen = set()
    for proof in proofs.values():
        group = proof["round_id"]
        if group in seen or proof["status"] == "存在冲突":
            raise ValueError("duplicate or conflicting payment assignment")
        seen.add(group)
        groups = defaultdict(dict)
        for item in proof["payments"]:
            key = evidence_store.source_key("chain", item["network"], item["tx_hash"],
                                            str(item["output"]), item["asset"])
            cell = dict(address=item["address"], asset=item["asset"], amount=item["amount"])
            if key not in outputs or outputs[key] != checksum(cell) or any(
                    key in rows for rows in (*result.values(), *groups.values())):
                raise ValueError("unavailable, changed or reused transaction output")
            confirmed = (proof["status"] == item["status"] == "已核实" and item["notices"]
                         and item["recipient"] and item["recipient"]["value"] == item["address"])
            groups["paid" if confirmed else "unresolved"][key] = checksum([group, item])
        for area in result:
            rows = groups[area]
            if journal is not None:
                state = increment_sources.project(journal, area, group, sequence, at, checksum([proof, rows]),
                                                  lambda: rows)
                if state.status()["business"] != "current":
                    raise ValueError("pending payment comparison")
                rows = journal.rows(area, group)
            increment_views.merge(result[area], rows)
    return result
