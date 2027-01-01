"""Committee-only, read-only index of the historical baseline.

Topic ownership is exact. A proposed link never changes history, contacts or money.
"""
from collections import Counter, defaultdict
import json
import re
from urllib.parse import parse_qsl

from . import history_store, ledger_import, review_import
from .storage import checksum


class Invalid(ValueError):
    pass


class Conflict(ValueError):
    pass


_TOPIC = r"[1-9][0-9]{0,17}"
_PROPOSAL = re.compile(r"^ {0,3}(?:[-*•]\s*)?(?:项目申请案(?:\s*/\s*Project Proposal)?|Project Proposal)"
                       r"\s*[:：]\s*(?:<br\s*/?>\s*)?(.*?)\s*$", re.I)
# A numeric segment after the topic is a floor, never a second topic.
_MAIN_POST = re.compile(r"https://talk\.nervos\.org/t/(?:(?![0-9]+/)[a-zA-Z0-9_-]+/)?("
                        + _TOPIC + r")(?:/1)?/?(?:[?#][^\s<>]*)?")


def _params(raw, unassigned):
    if len(raw) > 512:
        raise Invalid("历史资料查询条件过长")
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, errors="strict",
                          max_num_fields=5)
    except ValueError:
        pairs = None
    rules = {"revision": "[0-9a-f]{64}", "limit": "[1-9][0-9]?|100", "offset": "0|[1-9][0-9]{0,8}"}
    if not unassigned:
        rules["topic_id"] = _TOPIC
        rules["scope"] = "all|tracked|board_only"
    if (pairs is None or len(pairs) != len(dict(pairs))
            or any(k not in rules or not re.fullmatch(rules[k], v) for k, v in pairs)):
        raise Invalid("请核对历史资料的查询条件与分页")
    args = dict(pairs)
    if args.get("offset", "0") != "0" and "revision" not in args:
        raise Invalid("翻页需要历史资料版本")
    return args


def _title(value):
    # Only the declared project title. Do not surface rich text or embedded links.
    if not isinstance(value, str):
        return None
    text = " ".join(ledger_import.clean(value).split())
    if not text or re.search(r"[<>@]|://|\bckb1[a-z0-9]{30,}", text, re.I):
        return None
    return text[:180]


def _proposal(text):
    """Only an explicit proposal field with one unambiguous Talk main post."""
    if not isinstance(text, str):
        return None
    fields = [m[1] for _, line in review_import._unfenced_lines(text.splitlines())
              if (m := _PROPOSAL.fullmatch(line))]
    if len(fields) != 1:
        return None
    value = fields[0]
    link = re.fullmatch(r"\[([^\[\]]*)\]\(([^()\s]+)\)", value)
    match = _MAIN_POST.fullmatch(link[2] if link else value)
    if not match:
        return None
    if link and ("://" in link[1] or "talk.nervos.org" in link[1].casefold() or "/t/" in link[1]):
        label = _MAIN_POST.fullmatch(link[1])
        if not label or label[1] != match[1]:
            return None
    return match[1]


def _projects(conn, topic, scope):
    # Use the imported tracking set, never today's potentially different board.
    rows, contacts = {}, defaultdict(list)
    counts = defaultdict(Counter)
    for kind, tid, raw in conn.execute("""
            SELECT kind,topic,CASE WHEN kind IN ('tracking','talk_author','board_talk_author',
                   'talk_hint','board_talk_hint','talk_reply') THEN payload END
            FROM history_sources_v1 WHERE topic != '' AND (? = '' OR topic = ?)""", (topic, topic)):
        counts[tid][kind] += 1
        if not raw:
            continue
        body = json.loads(raw)
        if kind in ("tracking", "board_talk_author"):
            rows[tid] = dict(topic_id=tid, name=_title(body.get("name")) if kind == "tracking" else None,
                             scope="tracked" if kind == "tracking" else "board_only")
        if kind != "tracking":
            contacts[tid].append(body)

    items = []
    for tid in sorted(rows, key=int):
        row, count, posts = rows[tid], counts[tid], contacts[tid]
        if scope not in ("all", row["scope"]):
            continue
        author = next((p for p in posts if p.get("post_number") == 1), None)
        hints = [p for p in posts if p.get("unverified_hints")]
        complete = bool(author and author["thread_complete"] and all(p["complete"] for p in posts))
        # No contact value, post body, wallet or guessed identity crosses this boundary.
        contact = dict(state="unverified" if hints else "unknown",
                       hint_count=sum(len(p["unverified_hints"]) for p in hints) if author else None,
                       source_floors=sorted(p["post_number"] for p in hints),
                       posts_checked=len(posts) if author else None, complete=complete)
        items.append(dict(row, proposal_url=f"https://talk.nervos.org/t/{tid}/1" if author else None,
                          project_pages=count["project"], child_pages=count["child"],
                          attachments=count["media"], contact=contact))
    totals = dict(tracked=sum(i["scope"] == "tracked" for i in items),
                  board_only=sum(i["scope"] == "board_only" for i in items),
                  with_hints=sum(i["contact"]["state"] == "unverified" for i in items),
                  incomplete=sum(not i["contact"]["complete"] for i in items))
    return items, totals


def _unassigned(conn, expected):
    # Only root project pages. Do not count their duplicate source rows or children.
    tracked = {r[0] for r in conn.execute(
        "SELECT topic FROM history_sources_v1 WHERE kind='talk_author'")}
    assigned = Counter(r[0] for r in conn.execute(
        "SELECT topic FROM history_sources_v1 WHERE kind='project' AND topic != ''"))
    items = []
    for key, raw, fact in conn.execute("""
            SELECT h.source_id,h.payload,f.body FROM history_sources_v1 h
            JOIN fund_sources_v1 f ON f.ref='notion/' || h.source_id AND f.kind='project_page'
            WHERE h.kind='project' AND h.topic='' AND f.topic='' ORDER BY h.source_id"""):
        page, data = json.loads(raw), json.loads(fact)
        reasons = set(data["issues"]) & {"missing_topic", "unknown_topic", "topic_conflict"}
        history_store.require(len(reasons) == 1)
        reason = reasons.pop()
        tid = _proposal(page["body"].get("text", "")) if reason == "missing_topic" else None
        candidate = None
        if tid in tracked:
            candidate = dict(topic_id=tid, proposal_url=f"https://talk.nervos.org/t/{tid}/1",
                             assigned_pages=assigned[tid])
        items.append(dict(page_id=checksum(["project", key]), name=_title(data["fields"].get("title")),
                          reason=reason, candidate=candidate))
    history_store.require(len(items) == expected)
    links = Counter(i["candidate"]["topic_id"] for i in items if i["candidate"])
    for item in items:
        candidate = item["candidate"]
        if candidate:
            candidate["other_candidates"] = links[candidate["topic_id"]] - 1
    return items, dict(with_candidate=sum(links.values()), without_candidate=len(items)-sum(links.values()))


def query(conn, raw, *, unassigned):
    args = _params(raw, unassigned)
    history_store.require(conn.in_transaction)
    info = history_store.validate(conn)
    revision = checksum(info) if info else ""
    if args.get("revision", revision) != revision:
        raise Conflict("历史资料版本已变化，请从第一页重新读取")
    rows, counts = [], None
    if info:
        rows, counts = (_unassigned(conn, info["unassigned"]) if unassigned
                        else _projects(conn, args.get("topic_id", ""), args.get("scope", "all")))
    limit, start = int(args.get("limit", 25)), int(args.get("offset", 0))
    end = start + limit
    return dict(schema="spark.history." + ("unassigned" if unassigned else "projects") + ".v1",
                state="ready" if info else "not_imported", revision=revision, counts=counts,
                limit=limit, offset=start, total=len(rows), next_offset=end if end < len(rows) else None,
                items=rows[start:end])
