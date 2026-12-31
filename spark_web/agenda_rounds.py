"""Freeze inherited opinions separately from the committee's actual weekly submissions."""
import json
from . import notice_scope
from .meeting_agenda import opinion_items

BUCKETS = ("in_progress", "pending", "submitted", "pre_review")
SCHEMA = """
CREATE TABLE IF NOT EXISTS agenda_rounds(
    topic_id TEXT NOT NULL,week TEXT NOT NULL,bucket TEXT NOT NULL,
    data TEXT NOT NULL,PRIMARY KEY(topic_id,week));
"""


def read(conn, topic, week):
    row = conn.execute("SELECT data FROM agenda_rounds WHERE topic_id=? AND week=?", (topic,week)).fetchone()
    return json.loads(row["data"]) if row else {}


def write(conn, topic, week, info):
    conn.execute("INSERT OR REPLACE INTO agenda_rounds VALUES(?,?,?,?)",
                 (topic,week,info["bucket"],json.dumps(info,ensure_ascii=False)))


def publication_index(conn, topic=None):
    """Use the draft's review week, even if the public post was linked weeks later."""
    sql = """SELECT topic_id,reply_week,published_floor AS floor,published_post_id AS post_id,
                    basis_json,draft_content
             FROM review_drafts WHERE published_floor IS NOT NULL AND reply_week<>''"""
    if topic is not None:
        sql += " AND topic_id=?"
    result = {}
    for row in conn.execute(sql + " ORDER BY reply_week DESC,id DESC", (topic,) if topic is not None else ()):
        if not notice_scope.outside_round(row["basis_json"], row["draft_content"]):
            result.setdefault(row["topic_id"], []).append(
                dict(reply_week=row["reply_week"], floor=row["floor"], post_id=row["post_id"]))
    return result


def project_carry(info, week, posts):
    """Filter a frozen copy at read time. Unlinking restores the original snapshot.

    The immediate parent can itself have inherited votes. Discard only votes
    covered by a published round, never a later week's independent submissions.
    """
    parent = info.get("parent")
    if not parent or info.get("since") or info.get("bucket") == "in_progress":
        return info, None
    post = next((p for p in posts if p["reply_week"] < week
                 and p["post_id"] not in info.get("handled_posts", [])), None)
    if not post:
        return info, None
    cutoff = post["reply_week"]
    old = info.get("inherited", [])
    keep = [i for i in old if (i.get("origin_week") or parent) > cutoff]
    # Earlier versions sometimes cleared the votes during sync but kept the
    # parent pointer and a manual supplement. That round is still finished.
    if len(keep) == len(old) and min(parent, info.get("pre_week") or parent) > cutoff:
        return info, None
    current = dict(info, inherited=keep)
    current.pop("carried_resolution", None)
    if current.get("pre_week", "") <= cutoff:
        current["pre_week"] = ""
    return current, post


def inactive_publication(info, week, post, items):
    if post and not info.get("warning") and info.get("pre_week") != week and not opinion_items(items):
        return post
    return None


def context(conn, topic, week, info):
    posts = publication_index(conn, topic).get(topic, ()) if info.get("parent") else ()
    current, post = project_carry(info, week, posts)
    rows = conn.execute("""SELECT username,decision,note,updated_at FROM meeting_opinions
                           WHERE topic_id=? AND week=?""", (topic, week))
    from .review_reconcile import projected
    items = projected(conn,topic,week,current,merge(current, rows))
    return current, items, inactive_publication(current, week, post, items)


def prior_publication(conn, topic, week):
    return context(conn, topic, week, read(conn, topic, week))[2]


def merge(info, rows):
    keyed = {i["username"]:i for i in info.get("inherited", [])}
    boundary = info.get("archived_at_boundary", {})
    for row in rows:
        name = row["username"]
        if row["updated_at"] < info.get("since", "") or row["updated_at"] == boundary.get(name):
            continue
        item = dict(row)
        basis = info.get("opinion_bases", {}).get(name, {})
        origin = basis.get("origin_week")
        # A local note can overlay a frozen ballot only while that very
        # ballot is still in scope (a late publication can remove it).
        if origin and keyed.get(name, {}).get("origin_week") == origin:
            item.update(decision=keyed[name]["decision"], origin_week=origin)
        if item["decision"] and basis.get("decision_at"):
            item["decision_at"] = basis["decision_at"]
        keyed[name] = item
    for name, details in info.get("execution_ballots", {}).items():
        if name in keyed:
            keyed[name].update(details)
    return [keyed[k] for k in sorted(keyed)]


def effective(conn, topic, week):
    return context(conn, topic, week, read(conn, topic, week))[1]


def weekly_context(conn, week):
    published = publication_index(conn)
    groups, rounds = {}, {}
    for row in conn.execute("SELECT * FROM meeting_opinions WHERE week=? ORDER BY topic_id,username", (week,)):
        item = dict(row)
        item.pop("week")
        groups.setdefault(item.pop("topic_id"), []).append(item)
    for row in conn.execute("SELECT topic_id,data FROM agenda_rounds WHERE week=? ORDER BY rowid", (week,)):
        topic = row["topic_id"]
        info, post = project_carry(json.loads(row["data"]), week, published.get(topic, ()))
        from .review_reconcile import projected
        groups[topic] = projected(conn,topic,week,info,merge(info, groups.get(topic, [])))
        rounds[topic] = dict(info, prior_publication=inactive_publication(info, week, post, groups[topic]))
    return groups, rounds


def weekly(conn, week):
    return weekly_context(conn, week)[0]


def record_basis(conn, topic, week, info, username, note_only):
    """Freeze what the server offered. Never infer a read receipt from a note."""
    from .review_calendar import material
    prior = next((item for item in effective(conn, topic, week) if item["username"] == username), None) if note_only else None
    if not info:
        return prior
    info.get("archived_at_boundary", {}).pop(username, None)
    if not prior:
        info.setdefault("opinion_bases", {})[username] = dict(
            floor=info.get("floor"), version=material(info),
            request_floor=info.get("execution_targets", {}).get(username, ""))
    elif prior.get("decision"):
        basis = info.setdefault("opinion_bases", {}).setdefault(username, {})
        basis.setdefault("decision_at", prior.get("decision_at", prior["updated_at"]))
        if prior.get("origin_week"):
            basis["origin_week"] = prior["origin_week"]
    write(conn, topic, week, info)
    return prior


def period_reviews(info, items):
    """Read projection only. Never add previous opinions to effective votes."""
    reviewers = {r["username"] for r in items if not r.get("origin_week")}
    covered = {r["username"] for r in items if r.get("decision") and not r.get("origin_week")}
    pending = {r["username"] for r in items if r.get("decision") and r.get("origin_week")
               and info.get("warning") and not info.get("closed")}
    history = []
    for old in reversed(info.get("past", [])):
        rows = []
        for item in opinion_items(old["items"]):
            name = item["username"]
            previous = bool(item.get("origin_week"))
            if not previous:
                reviewers.add(name)
            needs = bool(not previous and name not in covered and not info.get("closed")
                         and old.get("bucket") == info.get("bucket") and item.get("decision"))
            if needs:
                pending.add(name)
            if not previous and item.get("decision"):
                covered.add(name)
            rows.append(dict(item, needs_review=needs,
                             basis=old.get("opinion_bases", {}).get(name)))
        if rows:
            history.append(dict(number=old["number"], floor=old.get("floor"),
                                reason=old.get("reason", ""), items=rows))
    return dict(period_reviews=history, period_reviewers=len(reviewers),
                pending_reviewers=sorted(pending), opinion_bases=info.get("opinion_bases", {}))


def archive(conn, topic, week, info, now, reason):
    items = opinion_items(effective(conn,topic,week))
    past = list(info.get("past",[]))
    if items:
        past.append(dict(bucket=info.get("bucket"),items=items,ended=now,reason=reason,
                         opinion_bases=info.get("opinion_bases", {}),
                         number=info["number"],floor=info.get("floor")))
    info.pop("opinion_bases", None)
    # Timestamps can tie (or a server clock can move backwards). Keep the
    # old physical rows for history, but never count them in the new round.
    boundary = dict(conn.execute("""SELECT username,updated_at FROM meeting_opinions
                                    WHERE topic_id=? AND week=? AND updated_at>=?""", (topic, week, now)))
    if boundary:
        info["archived_at_boundary"] = boundary
    else:
        info.pop("archived_at_boundary", None)
    info.pop("carried_resolution", None)
    info.pop("deferred_fingerprint", None)
    for key in ("execution_scene", "execution_override", "execution_ballots", "execution_host",
                "execution_request", "execution_targets", "execution_ambiguous", "execution_reminder"):
        info.pop(key, None)
    info.update(inherited=[],past=past,since=now,change=reason,warning="",pre_week="",closed=False,
                number=info.get("number",1)+1)
    # Keep immutable minutes, but withdraw the previous active result.
    old = conn.execute("SELECT * FROM async_minutes WHERE topic_id=? AND week=? ORDER BY id DESC LIMIT 1",
                       (topic,week)).fetchone()
    if old and old["outcome"]:
        conn.execute("""INSERT INTO async_minutes(topic_id,week,title,at,fingerprint,outcome,summary,opinions)
            VALUES(?,?,?,?,?,'','',?)""",(topic,week,old["title"],now,now,'{"items":[]}'))


def sync(conn, week, cards, pre, now):
    """Synchronize only known agenda cards. A project absent from a weekly report is not withdrawn."""
    from . import business_records, weekly_minutes, review_reconcile, review_calendar

    associations = review_reconcile.links(conn)
    previous = {}
    for row in conn.execute("SELECT * FROM agenda_rounds WHERE week<? ORDER BY week",(week,)):
        previous[row["topic_id"]] = (row["week"],json.loads(row["data"]))
    published = publication_index(conn)
    # Before round tracking existed, a saved pre-review or async minute proves the stage.
    known = {(p["week"],str(p["topic_id"])) for p in pre}
    legacy = dict(conn.execute("SELECT topic_id,max(week) FROM async_minutes WHERE week<? GROUP BY topic_id",(week,)))
    for w,topic in known:
        if w < week:
            legacy[topic] = max(w,legacy.get(topic,""))
    period = review_calendar.get(conn, review_calendar.EVENT + week)
    for topic, card in cards.items():
        if review_calendar.closed_for(period, topic):
            continue
        bucket = card["bucket"]
        if bucket not in BUCKETS or not topic.isdigit():
            continue
        info = read(conn,topic,week)
        before = dict(info)
        if not info:
            info = dict(bucket=bucket,number=1,inherited=[],past=[],pre_week="",warning="")
            prior, old = previous.get(topic,("",{}))
            if legacy.get(topic,"") > prior:
                prior = legacy[topic]
                old = dict(bucket="pre_review",pre_week=prior)
            handled = old.get("handled_posts",[])
            posts = published.get(topic, ())
            old, _ = project_carry(old, prior, posts)
            boundary = any(prior <= p["reply_week"] <= week and p["post_id"] not in handled for p in posts)
            if prior and old["bucket"] == bucket and not boundary and bucket != "in_progress":
                info.update(number=old.get("number",1),pre_week=old.get("pre_week",""),
                            latest_hash=old.get("latest_hash",""),
                            warning=old.get("warning",""),floor=old.get("floor",0),body=old.get("body",""))
                if "applicant_materials" in old:
                    info["applicant_materials"] = old["applicant_materials"]
                rows = effective(conn,topic,prior)
                info["inherited"] = [{**r,"origin_week":r.get("origin_week",prior)} for r in rows]
                info.update(parent=prior,handled_posts=handled)
            elif prior:
                info["number"] = old.get("number",1)+1
                if bucket == "in_progress":
                    info["change"] = "每周重新评审"
        elif info["bucket"] != bucket:
            archive(conn,topic,week,info,now,"阶段变更")
            info.pop("execution_materials", None)
            info.pop("applicant_materials", None)
            info.update(bucket=bucket,body="",latest_hash="",floor=0,handled_posts=publications(conn,topic,week))
        elif bucket == "in_progress" and info.get("inherited"):
            # Upgrade an already opened week. Retain all actual submissions.
            info.update(inherited=[], number=info["number"]+1, change="每周重新评审")
            info.pop("parent", None)
        if (week,topic) in known and bucket=="pre_review" and not info.get("since"):
            info["pre_week"] = week
        floor = card.get("latest_op_floor") or 0
        body = card.get("body_hash") or ""
        new_cycle = not before and info.get("change") == "每周重新评审"
        baseline = info.get("floor") or (0 if info.get("since") or new_cycle else card.get("previous_floor")) or 0
        latest = card.get("latest_hash")
        reason = ""
        if floor > baseline > 0:
            reason = f"申请人新增第 {floor} 楼"
        elif body and info.get("body") and body != info["body"]:
            reason = "申请人修改主帖"
        elif floor and floor == info.get("floor") and latest and info.get("latest_hash") and latest != info["latest_hash"]:
            reason = f"申请人修订第 {floor} 楼"
        material_key = "execution_materials" if bucket == "in_progress" else "applicant_materials"
        materials = card.get(material_key)
        if materials is not None:
            # Compare the application and all substantive updates, even when the
            # last floor is only a thank-you. A published terminal notice ends it.
            earlier = info.get(material_key)
            if earlier is not None:
                changed = sorted(int(n) for n in earlier.keys() | materials.keys() if earlier.get(n) != materials.get(n))
                if body and info.get("body") and body != info["body"]:
                    reason = "申请人修改主帖"
                elif not changed:
                    reason = ""
                elif bucket == "in_progress" and card.get("execution_impact"):
                    from . import review_impact
                    if not review_impact.requires_review(info, card["execution_impact"], changed):
                        reason = ""
                    else:
                        reason = ("申请人修改主帖" if 1 in changed else
                                  f"申请人修订第 {changed[-1]} 楼" if changed[-1] <= baseline else
                                  f"申请人新增第 {changed[-1]} 楼")
                elif 1 in changed:
                    reason = "申请人修改主帖"
                elif changed[-1] <= baseline:
                    reason = f"申请人修订第 {changed[-1]} 楼"
                else:
                    reason = f"申请人新增第 {changed[-1]} 楼"
            if bucket == "in_progress" and card.get("execution_terminal"):
                reason = ""
            if bucket == "in_progress" and card.get("execution_impact") is not None:
                info["execution_impact"] = card["execution_impact"]
            info[material_key] = materials
        linked = associations.get((week, topic), {})
        if reason and (bucket in ("pending","in_progress") or linked.get("later") == week):
            archive(conn,topic,week,info,now,reason)
            info["handled_posts"] = publications(conn,topic,week)
        elif reason or (floor>1 and not baseline and info["inherited"]):
            info["warning"] = (reason or "申请人有新增回复") + "，请复核此前意见"
        if floor > info.get("floor",0) or (floor and floor == info.get("floor") and latest):
            info["latest_hash"] = latest or ""
        info.update(title=card.get("title") or info.get("title") or topic,
                    floor=max(floor,info.get("floor",0)),body=body or info.get("body",""))
        if (bucket in ("pending", "pre_review") and info.get("parent") and info.get("inherited")
                and not info.get("warning") and not info.get("carried_resolution")):
            # Also handle an already-opened week after upgrading. Never refresh
            # frozen votes with edits subsequently made in an earlier week.
            prior = info["parent"]
            old, _ = project_carry(read(conn, topic, prior) or {"bucket": bucket},
                                   prior, published.get(topic, ()))
            votes = effective(conn, topic, prior)
            if [{**r, "origin_week":r.get("origin_week", prior)} for r in votes] == info["inherited"]:
                confirmed = weekly_minutes.carry(conn, topic, prior, old)
                if confirmed:
                    info["carried_resolution"] = confirmed
        if before!=info:
            write(conn,topic,week,info)
        # Earlier releases only archived pre-review votes. Fill in this week's
        # known cards on sync, never creating votes from inherited entries.
        if not closed(conn, topic, week, info) and conn.execute(
                "SELECT 1 FROM meeting_opinions WHERE topic_id=? AND week=? AND updated_at>=? LIMIT 1",
                (topic, week, info.get("since", ""))).fetchone():
            business_records.record(conn, topic, week, now, info["title"])


def publications(conn, topic, week):
    """Review boundaries only. The queue and funding ledger keep every publication."""
    return [post for post, basis, body in conn.execute(
        """SELECT published_post_id,basis_json,draft_content FROM review_drafts
           WHERE topic_id=? AND reply_week=? AND published_post_id IS NOT NULL ORDER BY id""",
        (topic, week)) if not notice_scope.outside_round(basis, body)]


def decision_drafts(conn, week, topic=None):
    """Drafts occupying the current round. Also used inside the final write transaction."""
    sql = """SELECT topic_id,published_post_id,basis_json,draft_content
             FROM review_drafts WHERE reply_week=?"""
    params = (week,)
    if topic is not None:
        sql += " AND topic_id=?"
        params += (topic,)
    handled = {}
    for key, post, basis, body in conn.execute(sql + " ORDER BY id", params):
        if post is not None and key not in handled:
            handled[key] = read(conn, key, week).get("handled_posts", ())
        if post not in handled.get(key, ()) and not notice_scope.outside_round(basis, body):
            yield key, basis


def closes_round(posts, info):
    return bool(set(posts) - set(info.get("handled_posts", ())))


def closed(conn,topic,week,info):
    return closes_round(publications(conn, topic, week), info)
