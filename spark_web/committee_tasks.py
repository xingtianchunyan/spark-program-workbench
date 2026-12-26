"""Read-only personal and liaison tasks over the same snapshot as the meeting panel.

Ballots use the canonical Talk member and routed review week. Draft queues
belong to a workbench login and a draft id; approving text never casts a vote
or completes the review. No task, review, or timeout is persisted by a read.
"""
from collections import defaultdict

from . import meeting_agenda, storage, topic_titles

LIAISON = "xingtianchunyan"


def _ballots(tasks, cards, opinions, member, week):
    liaison = member == LIAISON
    for card in cards:
        topic = card["topic_id"]
        if card.get("closed") and not card.get("number"):
            card["own_status"] = "待同步"
            continue
        by_member = {item["username"]: item for item in opinions.get(topic, ())}
        own = by_member.get(member, {})
        voted = member in meeting_agenda.VOTING_MEMBERS and own.get("decision") in meeting_agenda.OPINION_GROUP
        card["own_status"] = "已投票" if voted else "仅留言" if own.get("note") else "未表态"
        if card.get("closed") or card.get("archived"):
            continue
        # A warning about inherited material requires a fresh review even if
        # the older vote remains visible. Optional projects keep their seats.
        missing = [] if card.get("review_optional") else sorted(
            voter for voter in meeting_agenda.VOTING_MEMBERS
            if by_member.get(voter, {}).get("decision") not in meeting_agenda.OPINION_GROUP
            or (card.get("warning") and by_member[voter].get("origin_week")))
        row = dict(topic_id=topic, title=card["title"], kind="vote", status=card["own_status"],
                   week=card.get("review_week") or week, number=card.get("number"))
        if liaison:
            row["missing"] = missing
            if card.get("followup_required"):
                label = "已暂缓，仅跟进" if card.get("followup_deferred") else "跟进"
                row["next"] = " · ".join(filter(None, (label, card.get("followup_reason"))))
                tasks["followup"].append(row)
                continue
        if member in missing:
            row["next"] = "核对材料后重新表决" if voted else "核对材料并表决"
            tasks["vote"].append(row)
        elif missing:
            row["next"] = "等待其他委员表决" if not liaison else "跟进未表决委员"
            tasks["waiting"].append(row)


def _reviewers(draft, reviews, bindings, now):
    """Use the three voting members, as in the publication progress count."""
    by_member = {}
    for username, review in reviews.items():
        # A bound workbench account can have a different name from Talk.
        # Never match an existing unbound account just by its local username.
        member = bindings.get(username, username.casefold())
        if member in meeting_agenda.VOTING_MEMBERS:
            if review.get("decision") or not by_member.get(member, {}).get("decision"):
                by_member[member] = review
    missing, automatic = [], []
    for voter in sorted(meeting_agenda.VOTING_MEMBERS):
        _, _, action, _ = storage.review_progress(draft, by_member.get(voter), now)
        if not action:
            missing.append(voter)
        elif action["automatic"]:
            automatic.append(voter)
    return missing, automatic


def _drafts(conn, tasks, member, username, week, now):
    # Two bounded projections instead of loading each document, annotations,
    # historical revisions or private generation evidence into the panel.
    bindings = {name: (talk or "").strip().removeprefix("@").casefold()
                for name, talk in conn.execute("SELECT username,forum_username FROM users")}
    reviews = defaultdict(dict)
    for review in conn.execute("""SELECT r.draft_id,r.username,r.decision,r.reviewed_at,r.target_username,
                            r.approved_at,r.pending_since FROM review_draft_reviews r
                    JOIN review_drafts d ON d.id = r.draft_id WHERE d.published_post_id IS NULL"""):
        reviews[review["draft_id"]][review["username"]] = dict(review)
    for draft in conn.execute("""SELECT id,topic_id,title,reply_week,reply_number,review_started_at,created_at
                          FROM review_drafts WHERE published_post_id IS NULL ORDER BY created_at,id"""):
        actions = reviews.get(draft["id"], {})
        own = actions.get(username)
        _, _, action, _ = storage.review_progress(draft, own, now)
        missing, automatic = _reviewers(draft, actions, bindings, now)
        if not action:
            group, status, step = "review", "待审阅", "核对措辞并完成审阅"
        else:
            status = "超期自动已阅" if action["automatic"] else "已审阅"
            if missing:
                group, step = "waiting", "等待其他委员核稿"
            elif draft["reply_week"] == week:
                group, step = "reviewed", "核对审阅记录" if automatic else "查看审阅记录"
            else:
                # Keep active reviews across weeks; leave finished history in the archive.
                continue
        if own and own.get("approved_at"):
            status += " · 同意措辞"
        row = dict(topic_id=draft["topic_id"], title=draft["title"], draft_id=draft["id"], kind="review",
                   status=status, next=step, week=draft["reply_week"], number=draft["reply_number"])
        if member == LIAISON:
            row.update(missing=missing, automatic=automatic)
        tasks[group].append(row)


def build(conn, *, cards, opinions, member, username, week, now):
    tasks = dict(vote=[], review=[], waiting=[], followup=[], reviewed=[])
    _ballots(tasks, cards, opinions, member, week)
    _drafts(conn, tasks, member, username, week, now)
    topic_titles.fill([row for group in tasks.values() for row in group], conn)
    return tasks
