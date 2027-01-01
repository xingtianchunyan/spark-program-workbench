"""Read-only, matter-scoped public evidence. Never infer a requirement from a nearby reply."""
from datetime import datetime
import json

from . import (agenda_rounds, evidence_links, forum_intake, grant_history, mcp_access,
               meeting_drafts, payment_guard, review_calendar, review_publication, review_thread)
from .forum import TALK_ORIGIN
from .storage import checksum

_KINDS = ("original_grant", "effective_change", "prior_requirement", "current_submission")
_GRANT_LABELS = {"立项公示", "立项公告", "另一语言公示", "有条件立项"}

# Reviewed relations from the 2026-12-30 public capture, additional to the grant
# register. Each edge requires BOTH the exact submission and the cited post.
# The same floor's funding question must never inherit delivery requirements.
# (topic, target floor) -> (post id, body digest, [(kind, floor, post id, digest, label)])
_DELIVERY = {
    ("10644", 30): (27306, "bca7d8d2bd0d97f8b7d91c428d4099a61afdbcf06d2082b7c4504b7e0680f2cd", (
        ("prior_requirement", 14, 26084, "c4c9e8f6b09bb2fa0951b164fc1ce3128b7bb9efa27ddb62fb3c70e389fcd9b0",
         "委员会在首付款公告中重申最终验收条件"),
    )),
    ("10562", 30): (27108, "4e5583629fbda57156a7bf87284ccca2b659356c1dca519d33a958124b177a10", (
        ("effective_change", 24, 26175, "a1c7d2812c04522211a8d007d5e1e3e203a855ae25a6df19fb2b32d6b81746ba",
         "已同意延期，该回复没有确定新截止日"),
        ("prior_requirement", 27, 26723, "a3a795c8971e8c161b145bdd6b44648dbb9f743b4c712deeba5d87579dadb709",
         "委员会邀请补充非技术文档，不推定为新增验收门槛"),
        ("current_submission", 29, 26774, "0aeb95e527675478553fbd4eaa97483b66b809dbea2130c940b3e0c0a12be72e",
         "申请人在本次提交中指明的补充文档"),
    )),
}


# Human-selected anchors in the two reviewed deliveries above. Never search a
# different version for similar wording. These are navigation hints, not new
# acceptance conditions or amendments. No text is copied into the response.
_ANCHORS = {
    ("10644", "6f85534a23581089d12376b1ed4119268949f7d5d65bea3ff637fa39505c9bc6"): {
        "84a56a8b8f0db8648a2b1e36ce5ffccf61a4edde1959f639fe26a6a49f1502f8": ("frontend", "SDK"),
    },
    ("10562", "3165d77ade59ff2b55e91020ec29eddef2e17382f82e5974671ecc085a2aa73a"): {
        "a7564648900be05b58af17b3bbed803e7a3aa3b7f33bfd2ceb972f12a77dfd27": ("批准你的延期申请",),
        "da586b8a5a800f9b14b2c1fb2c030dd46788d8052dc841b08e749c07368c07e0": ("希望能邀请你补充面向非技术社区成员的文档",),
    },
}


def _anchors(result, rows, material):
    pins = _ANCHORS.get((result["topic_id"], material), {})
    for item in result["items"]:
        if (item["kind"] not in ("prior_requirement", "effective_change")
                or item["status"] != "已核实" or item["topic_id"] != result["topic_id"]):
            continue
        row = rows.get(item["floor"], {})
        if (row.get("restricted", True) or row.get("revision") != item["revision"]
                or row.get("post_id") != item["post_id"]):
            continue
        for phrase in pins.get(item["revision"], ()):
            text = row.get("text", "")
            if text.count(phrase) != 1:
                continue
            start = text.index(phrase)
            end = start + len(phrase)
            origin = item["relationship_id"]
            yield dict(clause_id=checksum(["spark.clause.v1", origin, start, end]), relationship_id=origin,
                       kind=item["kind"], status="待核实", topic_id=item["topic_id"], floor=item["floor"],
                       post_id=item["post_id"], revision=item["revision"], link=item["link"],
                       start=start, end=end, subject=result["resolved_subject"], target_revision=material)


def _archive(conn, topic):
    """Apply the thread's access policy even to a sibling language or announcement."""
    source = forum_intake.read(conn, topic)
    if not source:
        return {}
    review_thread._validate(source, topic)
    if review_thread._newer_mcp(conn, topic, source) or review_thread._stale(conn, topic, source["observed_at"]):
        return {}
    return source


def _matches(post, pid, digest, author):
    return (not post.get("restricted", True) and str(post["post_id"]) == str(pid)
            and post["digest"] == digest and checksum(post["username"]) == author)


def _lead_floors(conn, topic, week, floor, kind):
    """Follow recorded request pointers, not a time-ordered search for committee posts."""
    snapshot = review_calendar.get(conn, f"execution_snapshot:{topic}:{week}")
    part = {"milestone": "review", "final": "review", "extension": "change", "scope": "change"}.get(kind, kind)
    for row in snapshot.get("review_items", ()):
        if str(row.get("floor")) != str(floor) or part not in row.get("matters", {}):
            continue
        for field in ("origin_floor", "reply_floor"):
            raw = str(row.get(field, ""))
            if review_thread.NUMBER.fullmatch(raw) and int(raw) < floor:
                yield int(raw)


def _publication(conn, topic, week, number, floor, kind, material, posts):
    """A recorded publication has coordinates but no independently pinned public revision."""
    if not material or kind not in {"progress", "milestone", "final", "payment"}:
        return None
    sql = """SELECT published_floor,published_post_id,published_url,basis_json FROM review_drafts
             WHERE topic_id=? AND reply_week=? AND reply_number=? AND published_floor>?
             AND published_post_id IS NOT NULL ORDER BY published_floor DESC"""
    for n, pid, url, basis in conn.execute(sql, (topic, week, number, floor)):
        post = posts.get(str(n), {})
        if (post.get("restricted", True) or post["post_id"] != pid or not isinstance(url, str)
                or post["username"].casefold() not in mcp_access.MEMBERS):
            continue
        try:
            if review_publication.reply_coordinates(url) != (topic, n):
                continue
            data = json.loads(basis or "{}")
        except (ValueError, RecursionError):
            continue
        row = data.get("resolution") if isinstance(data, dict) else None
        if (not isinstance(row, dict) or not row.get("decision")
                or str(row.get("round")) != str(number)
                or meeting_drafts._topic_id(row.get("main_post_url")) != topic
                or str(row.get("request_floor")) != str(floor) or row.get("request_hash") != material):
            continue
        if kind == "payment":
            if row.get("reply_matter") == "funding":
                return n
        elif row.get("review_scene") == kind and row.get("reply_matter") != "funding":
            return n
    return None


def build(conn, topic, args, meta, rows):
    """After review_thread._basis has checked the selected matter. No body or private record leaves here."""
    week, subject = args["week"], args.get("subject", "primary")
    info = agenda_rounds.read(conn, topic, week)
    group = payment_guard.round_id(topic)
    number = info.get("number") or 0
    selected = meta["personal"]["subject"]
    floor, sep, kind = selected.partition("/")
    anchor = int((floor if sep else info.get("floor")) or 0)
    result = dict(schema="spark.review.evidence.v1", topic_id=topic, week=week, subject=subject,
                  resolved_subject=selected, round_number=number, grant_round=group,
                  target_floor=anchor or None, items=[], missing=list(_KINDS), clause_candidates=[])
    if not number or not anchor:
        return result

    # The caller already validated this archive (including post revisions) in the same transaction.
    source = forum_intake.read(conn, topic) if meta["source"] == "forum_intake" and not meta["stale"] else {}
    posts = source.get("posts", {})
    target = posts.get(str(anchor), {})
    # Scope follows the assessment even when the reader opens a different floor or revision.
    items = result["items"]
    seen = set()

    def add(requested, tid, n, relation, post, *, status="已核实", reason=""):
        if (tid, n) in seen:
            return
        seen.add((tid, n))
        if post.get("restricted", True):
            status, reason = "资料缺失", "来源当前不可见或没有可复核的完整归档"
            post = {}
        category = requested if status in {"已核实", "部分核实"} else "lead"
        item = dict(kind=category, subject=subject, source_type="talk", topic_id=tid, floor=n,
                    post_id=post.get("post_id"), revision=post.get("revision"), link=f"{TALK_ORIGIN}/t/{tid}/{n}",
                    relation=relation if category == requested else "待核对来源", status=status, reason=reason)
        if category != "lead":
            role = {"original_grant": "commitment", "current_submission": "delivery"}.get(category, "requirement")
            dest = evidence_links.Target(group, group, week, str(number), selected,
                                         requirement=category, material=target.get("revision", ""))
            ref = evidence_links.Reference(tid, n, str(post["post_id"]), post["revision"])
            item["relationship_id"] = evidence_links.key(dest, ref, role)
            if category in result["missing"]:
                result["missing"].remove(category)
        items.append(item)

    material = source.get("review", {}).get("materials", {}).get(str(anchor))
    adopted = info.get("execution_materials") or info.get("applicant_materials") or {}
    visible = rows.get(anchor, {})
    applicant = (visible.get("role") == "applicant" and not target.get("restricted", True)
                 and visible.get("revision") == target["revision"]
                 and target["username"].casefold() not in mcp_access.MEMBERS)
    bound = applicant and material and material == adopted.get(str(anchor))
    if bound:
        add("current_submission", topic, anchor, "本事项对应的申请人材料", target,
            reason="核对到本轮材料指纹，未判定交付是否达标")
    else:
        add("lead", topic, anchor, "事项定位楼层", target, status="待核实",
            reason="无法核对本轮申请人材料指纹，请对照本轮采用版本")

    grant = grant_history.GRANTS.get(group, {})
    delivery = _DELIVERY.get((topic, anchor))
    if delivery and kind in {"milestone", "final"} and group == topic:
        pid, digest, relations = delivery
        # The target author is independently pinned by the reviewed original proposal.
        applicant_pin = next((r["author_digest"] for r in grant.get("refs", ())
                              if r["floor"] == 1 and r["topic_id"] == topic), None)
        match = bound and _matches(target, pid, digest, applicant_pin)
        for category, n, expected_id, body, label in relations:
            post = posts.get(str(n), {})
            author = applicant_pin if category == "current_submission" else checksum("xingtianchunyan")
            if match and _matches(post, expected_id, body, author):
                add(category, topic, n, label, post)
            else:
                add(category, topic, n, label, post, status="待核实",
                    reason="本次提交或关联楼层与已核实版本不一致")

    if grant.get("kind") == "grant" and topic in grant["topics"]:
        archives = {topic: source}
        for pin in grant["refs"]:
            tid, n, label = pin["topic_id"], pin["floor"], pin["label"]
            if tid not in grant["topics"] or payment_guard.round_id(tid) != group:
                continue
            if tid == topic and n >= anchor:
                continue
            formal = label in _GRANT_LABELS
            if not formal and (tid != topic or label not in {"申请人接受条件", "修订计划", "预算更正", "申请人接受报价"}):
                continue
            if tid not in archives:
                archives[tid] = _archive(conn, tid)
            post = archives[tid].get("posts", {}).get(str(n), {})
            if not post.get("restricted", True) and not target.get("restricted", True):
                if datetime.fromisoformat(post["created_at"]) > datetime.fromisoformat(target["created_at"]):
                    continue
            matches = _matches(post, pin["post_id"], pin["digest"], pin["author_digest"])
            if formal and matches and post["username"].casefold() in mcp_access.MEMBERS:
                add("original_grant", tid, n, label, post, status="部分核实" if grant["conflict"] else "已核实",
                    reason="公告定位已核实，金额仍有争议" if grant["conflict"] else "仅核实原公告，不推定后续条件已满足")
            else:
                add("lead", tid, n, label if matches else "原依据待核", post,
                    status="待核实" if matches else "存在冲突",
                    reason="尚无独立生效依据" if matches else "原楼、编号、作者或正文与已核实记录不一致")
    if bound:
        published = _publication(conn, topic, week, number, anchor, kind, material, posts)
        if published:
            add("lead", topic, published, "本事项已关联公开回复", posts[str(published)], status="待核实",
                reason="发布记录未保存公开正文版本，不能据此认定正式要求")
    for n in _lead_floors(conn, topic, week, anchor, kind):
        add("lead", topic, n, "关联材料或回复", posts.get(str(n), {}), status="待核实",
            reason="有关联线索，未核实为正式要求")
    if anchor > 1:
        add("lead", topic, 1, "首帖", posts.get("1", {}), status="待核实",
            reason="仅供对照，不能推断为立项当日原文")
    if bound:
        result["clause_candidates"] = list(_anchors(result, rows, target["revision"]))
    return result
