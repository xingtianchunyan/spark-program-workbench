"""Committee-only, local Talk text. A vote records available versions, never a read receipt."""
import json
import re
from urllib.parse import parse_qsl

from . import (agenda_rounds, execution_context, forum_intake, mcp_access, mcp_history, mcp_tools,
               meeting_agenda, project_lifecycle, review_calendar as calendar,
               review_materials, review_matters, review_opening)
from .forum import TALK_ORIGIN
from .review_focus import Changed
from .storage import checksum

NUMBER = re.compile("[1-9][0-9]{0,14}")
HASH = re.compile("[a-f0-9]{64}")


def _args(raw):
    if len(raw) > 512:
        raise ValueError
    pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=11, errors="strict")
    args = dict(pairs)
    if (len(args) != len(pairs) or not all(args.values())
            or set(args) - {"topic_id", "week", "subject", "limit", "after", "snapshot", "floor", "revision", "reference_revision", "format", "compare"}
            or "compare" in args and (args["compare"] != "previous" or "week" not in args)
            or args.get("format", "plain") not in {"structured", "plain"}
            or "topic_id" not in args or "subject" in args and "week" not in args
            or any(not NUMBER.fullmatch(args[k]) for k in ("topic_id", "limit", "after", "floor") if k in args)
            or any(not HASH.fullmatch(args[k]) for k in ("revision", "snapshot", "reference_revision") if k in args)
            or "reference_revision" in args and "week" not in args
            or "after" in args and "snapshot" not in args
            or "floor" in args and ("limit" in args or "after" in args)
            or "revision" in args and "floor" not in args or int(args.get("limit", 20)) > 50):
        raise ValueError
    if "week" in args:
        meeting_agenda.validate_week(args["week"])
    return args


def _stale(conn, topic, stamp):
    panel = calendar.get(conn, "panel_posts:" + topic)
    failed = calendar.get(conn, forum_intake.REVIEW_FAILURE + topic)
    return bool(failed and not review_materials._newer(stamp, failed.get("at"))
                or review_materials._newer(panel.get("at"), stamp))


def _validate(source, topic):
    if source["topic_id"] != topic:
        raise ValueError("主题归属异常")
    forum_intake.validate_snapshot(source)
    for post in source["posts"].values():
        project_lifecycle._check_post(post)


def _basis_key(topic, week, member, subject):
    return f"review_thread_basis:{topic}:{week}:{member}:{subject}"


def _newer_mcp(conn, topic, source):
    # A refresh of known projects can advance the MCP thread independently of
    # the archival scan. Its visible set may have shrunk, even to zero posts.
    other = calendar.get(conn, mcp_history.KEY + topic)
    return review_materials._newer(other.get("as_of"), source["observed_at"])


def remember(conn, topic, week, member, subject, at):
    """Same transaction as the ballot. Save no text and never infer a legacy basis."""
    if member not in meeting_agenda.VOTING_MEMBERS or not NUMBER.fullmatch(str(topic)):
        return
    source = forum_intake.read(conn, topic)
    key = _basis_key(topic, week, member, subject)
    if not source or _stale(conn, topic, source["observed_at"]) or _newer_mcp(conn, topic, source):
        # Do not silently reuse an older vote's snapshot for an unverifiable new vote.
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
        return
    _validate(source, topic)
    versions = {n: p["revision"] if not p["restricted"] else None for n, p in source["posts"].items()}
    manifest = checksum([topic, versions])
    conn.execute("INSERT OR IGNORE INTO meta VALUES (?,?)",
                 ("review_thread_versions:" + manifest, json.dumps(versions)))
    calendar.put(conn, key, dict(manifest=manifest, at=at, observed_at=source["observed_at"]))


def primary(info, floor, scene):
    if info.get("bucket") == "in_progress":
        return f"{floor or info.get('floor') or 0}/{scene or 'progress'}"
    return info["bucket"]


def _basis(conn, topic, args, member, rows, current):
    week = args["week"]
    info = agenda_rounds.read(conn, topic, week)
    signal = {}
    subject = args.get("subject", "primary")
    if info.get("bucket") == "in_progress":
        signal = execution_context.describe(conn, topic, week)
    main = subject == "primary"
    if not main:
        if not signal:
            raise ValueError("本期无在研评审")
        state = review_matters._read(conn, week, topic)
        issued = review_matters._issued(state, signal, info)
        if subject not in issued:
            raise ValueError("事项与本期材料不符")
        main = bool(issued[subject].get("primary"))
    elif info:
        subject = primary(info, signal.get("request_floor"), signal.get("scene"))
    status = review_materials.status(conn, topic, week)
    adopted = {k: status[k] for k in ("basis_floor", "latest_floor", "changed_floors", "pending", "version")}
    adopted["available"] = bool(info)
    personal = dict(subject=subject, available=False, primary=main)
    basis = calendar.get(conn, _basis_key(topic, week, member, subject))
    if not info or not basis or not current:
        personal["reason"] = "没有可核实的本人同一事项表态依据，不能推断整帖变化"
        return adopted, personal
    prior = calendar.get(conn, "review_thread_versions:" + basis["manifest"])
    if not prior or checksum([topic, prior]) != basis["manifest"]:
        personal["reason"] = "上次表态依据不完整"
        return adopted, personal
    personal.update(available=True, at=basis["at"], observed_at=basis["observed_at"],
                    added=[], edited=[], unavailable=[])
    for n in sorted(set(rows) | set(map(int, prior))):
        row = rows.get(n)
        if not row or row["restricted"] or (str(n) in prior and not prior[str(n)]):
            personal["unavailable"].append(n)
        elif str(n) not in prior:
            personal["added"].append(n)
        elif prior[str(n)] != row["revision"]:
            personal["edited"].append(n)
            row["previous_revision"] = prior[str(n)]
    return adopted, personal


def _post(topic, floor, post, owner):
    row = dict(floor=floor, post_id=post["post_id"], link=f"{TALK_ORIGIN}/t/{topic}/{floor}",
               restricted=post["restricted"])
    if not row["restricted"]:
        row.update(username=mcp_tools.clean(post["username"]), role=mcp_history._role(post["username"], owner),
                   text=mcp_tools.clean(post["text"]), revision=post["revision"], partial=False,
                   created_at=post["created_at"], updated_at=post["updated_at"])
    return row


def _read(conn, topic):
    source = forum_intake.read(conn, topic)
    if source:
        _validate(source, topic)
    if source and not _newer_mcp(conn, topic, source):
        owner = source["posts"]["1"].get("username", "").casefold()
        rows = {int(n): _post(topic, int(n), post, owner) for n, post in source["posts"].items()}
        gaps = source.get("gaps", [])
        stamp = source["observed_at"]
        meta = dict(source="forum_intake", observed_at=stamp, gaps=gaps,
                    stale=_stale(conn, topic, stamp), complete=not gaps and not any(p["restricted"] for p in rows.values()))
    else:
        # Legacy MCP caches have no reliable post ID or public username. Refetch
        # timestamps are excluded from revision IDs even for this fallback.
        data, posts = mcp_history.load(conn, topic)
        opening = review_opening.read(conn, topic) if not source else {}
        if not posts and not source and not opening and not conn.execute(
                "SELECT 1 FROM projects WHERE topic_id=? UNION ALL SELECT 1 FROM agenda_rounds WHERE topic_id=? LIMIT 1",
                (topic, topic)).fetchone():
            raise LookupError
        rows = {}
        for n, p in posts.items():
            row = dict(floor=n, post_id=None, link=p["link"], restricted=False, username=None, role=p["role"],
                       text=p["text"], created_at=p["at"], updated_at=p["updated_at"], partial=p["partial"])
            rows[n] = dict(row, revision=checksum([topic, row]))
        # Do not return any prior text, identity, revision or versions for
        # absent posts, or lift a restriction using a less detailed cache.
        for floor, post in source.get("posts", {}).items():
            n = int(floor)
            if n not in rows or post["restricted"]:
                rows[n] = dict(floor=n, post_id=None, restricted=True, link=f"{TALK_ORIGIN}/t/{topic}/{n}")
        gaps = forum_intake.gaps(rows)
        meta = dict(source=data["source"], observed_at=data["as_of"], gaps=gaps,
                    stale=data["stale"] or _stale(conn, topic, data["as_of"]),
                    complete=bool(data["complete"] and not gaps and not any(
                        p["restricted"] or p["partial"] for p in rows.values())))
        if opening:
            # Keep observations separate. An older agenda may claim to be
            # complete, but the opening verifies neither its text nor replies.
            at = opening["observed_at"]
            post = opening.get("post")
            newer = _newer_mcp(conn, topic, opening)
            hidden = dict(floor=1, post_id=None, restricted=True, link=f"{TALK_ORIGIN}/t/{topic}/1")
            if post and newer and data["source"] == "agenda" and not meta["stale"]:
                # A newer agenda can omit a now-hidden original.
                if 1 not in rows:
                    rows[1] = hidden
                    meta.update(complete=False, opening_status="stale", gaps=forum_intake.gaps(rows))
            else:
                stale = newer or _stale(conn, topic, at)
                rows = {1: _post(topic, 1, post, post["username"].casefold()) if post and not stale else hidden}
                meta = dict(source="review_opening", observed_at=at, complete=False, stale=stale,
                            opening_status="stale" if post and stale else opening["status"], gaps=[])
    meta.update(available=any(p.get("text") for p in rows.values()), total=len(rows),
                restricted=sum(r["restricted"] for r in rows.values()))
    if meta["stale"]:
        meta["complete"] = False
    return meta, rows


def _one(conn, topic, rows, meta, n, revision):
    current = rows.get(n)
    if not current or current["restricted"] and revision:
        raise LookupError
    if current["restricted"]:
        return current
    selected = current if not revision or revision == current["revision"] else None
    versions = [dict(revision=current["revision"], observed_at=meta["observed_at"], updated_at=current["updated_at"])]
    if meta["source"] == "forum_intake":
        for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ?", (f"forum_prior:{topic}:{n}:*",)):
            saved = json.loads(raw)
            post = saved["post"]
            project_lifecycle._check_post(post)
            if post["post_id"] != current["post_id"] or key.split(":")[-1] != post["revision"]:
                raise ValueError("历史楼层归属异常")
            if post["restricted"]:
                continue
            versions.append(dict(revision=post["revision"], observed_at=saved["observed_at"],
                                 updated_at=post["updated_at"]))
            if revision == post["revision"]:
                selected = _post(topic, n, post, (rows[1].get("username") or "").casefold())
    if not selected:
        raise LookupError
    return dict(selected, current_revision=current["revision"],
                revisions=sorted(versions, key=lambda v: v["updated_at"], reverse=True))


def query(conn, raw, member):
    if member not in mcp_access.MEMBERS:
        raise PermissionError
    args = _args(raw)
    topic = args["topic_id"]
    meta, rows = _read(conn, topic)
    if "week" in args:
        meta["week"] = args["week"]
        meta["adopted"], meta["personal"] = _basis(conn, topic, args, member, rows,
                                                   meta["source"] == "forum_intake" and not meta["stale"])
        from . import review_evidence, review_references
        meta["evidence"] = review_evidence.build(conn, topic, args, meta, rows)
        meta.update(review_references.view(conn, topic, args, member, meta["evidence"], meta["personal"]["primary"]))
        if "compare" in args:
            from . import review_cross_week
            current = meta["source"] == "forum_intake" and not meta["stale"]
            meta["cross_week"] = review_cross_week.build(conn, topic, args["week"], member,
                                                         meta["personal"], rows, current)
    snapshot = checksum([topic, member, meta, {n: p.get("revision") for n, p in rows.items()}])
    if args.get("snapshot", snapshot) != snapshot:
        raise Changed
    after = None
    if "floor" in args:
        posts = [_one(conn, topic, rows, meta, int(args["floor"]), args.get("revision"))]
    else:
        limit = int(args.get("limit", 20))
        numbers = [n for n in sorted(rows) if n > int(args.get("after", 0))]
        posts = [rows[n] for n in numbers[:limit]]
        if len(numbers) > limit:
            after = posts[-1]["floor"]
    if args.get("format") == "structured" and not meta["stale"] and meta["source"] in ("forum_intake", "review_opening"):
        from . import review_format_store
        review_format_store.attach(conn, topic, posts)
    return dict(schema="spark.review.thread.v1", topic_id=topic, snapshot=snapshot, posts=posts,
                next_after=after, text_format="redacted_plain_text", **meta)
