"""Freeze inherited opinions separately from the committee's actual weekly submissions."""
import json
from .meeting_agenda import opinion_items, week_start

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


def merge(info, rows):
    keyed = {i["username"]:i for i in info.get("inherited", [])}
    keyed.update((r["username"],dict(r)) for r in rows if r["updated_at"] >= info.get("since",""))
    return [keyed[k] for k in sorted(keyed)]


def effective(conn, topic, week):
    rows = conn.execute("""SELECT username,decision,note,updated_at FROM meeting_opinions
                           WHERE topic_id=? AND week=?""", (topic, week))
    return merge(read(conn,topic,week), rows)


def weekly(conn, week):
    groups = {}
    for row in conn.execute("SELECT * FROM meeting_opinions WHERE week=? ORDER BY topic_id,username", (week,)):
        item = dict(row)
        item.pop("week")
        groups.setdefault(item.pop("topic_id"), []).append(item)
    for row in conn.execute("SELECT topic_id,data FROM agenda_rounds WHERE week=?", (week,)):
        topic = row["topic_id"]
        groups[topic] = merge(json.loads(row["data"]), groups.get(topic, []))
    return groups


def archive(conn, topic, week, info, now, reason):
    items = opinion_items(effective(conn,topic,week))
    past = list(info.get("past",[]))
    if items:
        past.append(dict(bucket=info.get("bucket"),items=items,ended=now,reason=reason,
                         number=info["number"],floor=info.get("floor")))
    info.pop("carried_resolution", None)
    info.pop("deferred_fingerprint", None)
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
    from . import business_records, weekly_minutes

    previous = {}
    for row in conn.execute("SELECT * FROM agenda_rounds WHERE week<? ORDER BY week",(week,)):
        previous[row["topic_id"]] = (row["week"],json.loads(row["data"]))
    published = {}
    for d in conn.execute("SELECT topic_id,reply_week,published_at,published_post_id FROM review_drafts WHERE published_floor IS NOT NULL"):
        when = d["reply_week"]
        try:
            when = max(when,week_start(d["published_at"]))
        except (ValueError,TypeError):
            pass
        if when <= week:
            published.setdefault(d["topic_id"],[]).append((when,d["published_post_id"]))
    # Before round tracking existed, a saved pre-review or async minute proves the stage.
    known = {(p["week"],str(p["topic_id"])) for p in pre}
    legacy = dict(conn.execute("SELECT topic_id,max(week) FROM async_minutes WHERE week<? GROUP BY topic_id",(week,)))
    for w,topic in known:
        if w < week:
            legacy[topic] = max(w,legacy.get(topic,""))
    for topic, card in cards.items():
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
            boundary = any(w>=prior and pid not in handled for w,pid in published.get(topic,[]))
            if prior and old["bucket"] == bucket and not boundary and bucket != "in_progress":
                info.update(number=old.get("number",1),pre_week=old.get("pre_week",""),
                            latest_hash=old.get("latest_hash",""),
                            warning=old.get("warning",""),floor=old.get("floor",0),body=old.get("body",""))
                rows = effective(conn,topic,prior)
                info["inherited"] = [{**r,"origin_week":r.get("origin_week",prior)} for r in rows]
                info.update(parent=prior,handled_posts=handled)
            elif prior:
                info["number"] = old.get("number",1)+1
                if bucket == "in_progress":
                    info["change"] = "每周重新评审"
        elif info["bucket"] != bucket:
            archive(conn,topic,week,info,now,"阶段变更")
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
        if reason and bucket in ("pending","in_progress"):
            archive(conn,topic,week,info,now,reason)
            info["handled_posts"] = publications(conn,topic,week)
        elif reason or (floor>1 and not baseline and info["inherited"]):
            info["warning"] = (reason or "申请人有新增回复") + "，请复核此前意见"
        if floor > info.get("floor",0) or (floor and floor == info.get("floor") and latest):
            info["latest_hash"] = latest or ""
        info.update(title=card.get("title") or info.get("title") or topic,
                    floor=max(floor,info.get("floor",0)),body=body or info.get("body",""))
        if info.get("parent") and not info.get("since") and any(
                info["parent"]<=w<week and pid not in info.get("handled_posts",[])
                for w,pid in published.get(topic,[])):
            info["inherited"] = []
            info.pop("carried_resolution", None)
            info["pre_week"] = ""
        if (bucket in ("pending", "pre_review") and info.get("parent") and info.get("inherited")
                and not info.get("warning") and not info.get("carried_resolution")):
            # Also handle an already-opened week after upgrading. Never refresh
            # frozen votes with edits subsequently made in an earlier week.
            prior = info["parent"]
            old = read(conn, topic, prior) or {"bucket": bucket}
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


def publications(conn,topic,week):
    return [r[0] for r in conn.execute("""SELECT published_post_id FROM review_drafts
        WHERE topic_id=? AND reply_week=? AND published_post_id IS NOT NULL ORDER BY id""",(topic,week))]


def closed(conn,topic,week,info):
    return bool(set(publications(conn,topic,week))-set(info.get("handled_posts",[])))
