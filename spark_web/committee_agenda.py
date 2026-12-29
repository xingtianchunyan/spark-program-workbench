"""A single, week-scoped queue for the web app, sidebar, meeting and roster.

A project stage and a vote are different facts. A candidate enters through a
current source or an actual committee review, never an archived AI opinion.
"""
import json
import re

from . import agenda_rounds, agenda_status, execution_context, live_meeting, weekly_roster

TOPIC = re.compile(r"[1-9][0-9]{0,14}")
BUCKETS = live_meeting.BUCKETS


def stages(classified):
    """Resolve overlaps by Topic ID. Terminal posts cannot become new candidates."""
    phase = {}
    for key in ("submitted", "pending", "in_progress", "rejection", "completion", "closure"):
        for row in classified.get(key) or []:
            phase[str(row.get("id"))] = key
    spark = classified.get("spark_program") or {}
    for key in ("official", "non_proposal"):
        for row in spark.get(key) or []:
            phase.setdefault(str(row.get("id")), "other")
    return phase


def is_quiet_pending(conn, topic, week, info, opinions, *, active=None):
    """An unanswered update or a real review takes priority over an idle seat.

    Before the complete roster, Pending cards appeared in panel only when
    there was something to discuss. Preserve this distinction on upgrade.
    """
    if opinions or info.get("warning") or info.get("change") == "重新评审":
        return False
    if active is not None:
        return not active
    roster = weekly_roster.snapshot(conn, week)
    if "panel" in roster:
        return str(topic) not in roster["panel"] or str(topic) in roster.get("quiet_pending", ())
    saved = conn.execute("SELECT value FROM meta WHERE key='panel_agenda'").fetchone()
    if saved:
        old = json.loads(saved[0])
        if old.get("week") == week:
            return str(topic) not in old.get("order", {}).get("pending", ())
    return True


class Agenda:
    def __init__(self, week, refreshed, classified, weekly, selections):
        self.week = week
        self.cached = weekly_roster.current_agenda(week, refreshed or {})
        self.board = classified
        self.stages = stages(classified)
        self.formal = {}
        for phase in weekly_roster.RECURRING:
            for post in classified.get(phase) or []:
                topic = str(post.get("id"))
                if self.stages.get(topic) == phase and TOPIC.fullmatch(topic):
                    self.formal.setdefault(topic, post)
        self.weekly = {str(r["topic_id"]): r for r in weekly if r["bucket"] in agenda_rounds.BUCKETS}
        self.selections = selections
        self.index_cards()

    def index_cards(self):
        """Execution assessment may replace cached In-Progress cards during sync."""
        self.live = {}
        self.order = {}
        for bucket in agenda_rounds.BUCKETS:
            ids = []
            for row in (self.cached.get("items") or {}).get(bucket, []):
                topic = str(row["post_id"])
                self.live.setdefault(topic, dict(row, bucket=bucket))
                ids.append(topic)
            if bucket in BUCKETS:
                self.order[bucket] = ids

    def cards(self, rounds):
        """Sync rounds for the complete roster independently of reply needs."""
        cards = {topic: dict(bucket="pre_review", title=title) for topic, title in self.selections.items()}
        for topic, row in self.weekly.items():
            cards[topic] = dict(bucket=row["bucket"], title=row.get("title"))
        for topic, signal in self.cached.get("applicant_updates", {}).items():
            if signal.get("bucket") in BUCKETS:
                cards[str(topic)] = dict(signal)
        for topic, row in self.live.items():
            cards[topic] = {**cards.get(topic, {}), **row}
        for topic, post in self.formal.items():
            cards.setdefault(topic, dict(bucket=self.stages[topic], title=post.get("title")))
        for topic in list(cards):
            card = cards[topic]
            previous = rounds.get(topic, {}).get("bucket")
            if card["bucket"] == "pre_review" and previous in weekly_roster.RECURRING:
                card["bucket"] = previous
            card["bucket"] = self.stages.get(topic, card["bucket"])
            if card["bucket"] not in agenda_rounds.BUCKETS or not TOPIC.fullmatch(topic):
                del cards[topic]
        return cards

    def project(self, conn, opinions, rounds, *, meetings=None):
        """Project before filtering. Read-only even on the first sidebar visit."""
        order = self.order
        if not self.cached.get("updated_at") and not any(order.values()):
            saved = conn.execute("SELECT value FROM meta WHERE key='panel_agenda'").fetchone()
            snapshot = json.loads(saved[0]) if saved else {}
            if snapshot.get("week") == self.week:
                order = snapshot["order"]
        active = {str(topic): key for key in reversed(BUCKETS) for topic in order.get(key, [])}
        sequence = dict.fromkeys(str(t) for key in BUCKETS for t in order.get(key, []))
        sequence.update(dict.fromkeys(self.weekly))
        sequence.update(dict.fromkeys(self.selections))
        from . import review_calendar
        for topic, _ in review_calendar.open_pre_reviews(conn, self.week):
            if topic not in self.stages:
                sequence.setdefault(topic)
        # A pre-upgrade panel snapshot lists only discussions. Append the
        # remaining active board projects without reordering existing cards.
        sequence.update(dict.fromkeys(self.formal))
        roster = weekly_roster.snapshot(conn, self.week)
        ended = set()
        if not self.board:
            # A cold read may have only the persisted weekly roster. A round
            # by itself cannot prove membership or override a known closure.
            for topic, member in roster.get("members", {}).items():
                if member.get("terminal_stage"):
                    ended.add(topic)
                elif (member.get("phase") in weekly_roster.RECURRING
                        and rounds.get(topic, {}).get("bucket") == member["phase"]):
                    sequence.setdefault(topic)
        for topic, info in rounds.items():
            if info["bucket"] == "pre_review" and (opinions.get(topic) or info.get("since")
                                                   or info.get("warning") or info.get("past")):
                sequence.setdefault(topic)
        queued = live_meeting.queued_topics(conn, self.week)
        frozen = set(queued)
        for topic in queued:
            sequence.setdefault(topic)
        groups = {key: [] for key in BUCKETS}
        for topic in sequence:
            if topic in ended or not TOPIC.fullmatch(topic):
                continue
            info = rounds.get(topic, {})
            report = self.weekly.get(topic)
            source = self.live.get(topic, {})
            bucket = self.stages.get(topic) or info.get("bucket") or active.get(topic) or (
                report["bucket"] if report else "pre_review")
            if bucket not in groups:
                continue
            if topic not in frozen and bucket == "pre_review" and info.get("prior_publication"):
                continue
            board = self.formal.get(topic, {})
            title = (source.get("title") or board.get("title") or info.get("title") or (report or {}).get("title")
                     or self.selections.get(topic) or "#" + topic)
            card = dict(source, post_id=topic, title=title, bucket=bucket)
            if board:
                card.setdefault("author", board.get("original_poster_username") or board.get("author") or "")
                card.setdefault("url", board.get("url") or "https://talk.nervos.org/t/" + topic)
            if bucket == "in_progress":
                if not source and info.get("floor") and info.get("bucket") == bucket:
                    # A restart loses the in-memory roster. Use a persisted excerpt
                    # only when its floor and both hashes match this exact round.
                    from . import panel_details
                    saved = panel_details._cached_posts(conn, topic, info, info["floor"])
                    if saved:
                        card.update(latest_op_floor=info["floor"], latest_op_content=(saved.get("update") or "")[:300])
                signal = execution_context.describe(conn, topic, self.week, meetings=meetings)
                if signal.get("terminal") and topic not in frozen:
                    continue
                if signal:
                    card["execution"] = signal
                    if signal.get("has_evidence"):
                        card["overdue_7d"] = not card.get("stale") and signal.get("recommendation") == "提醒更新"
            elif bucket == "pending":
                # The independent MCP process has no in-memory forum cards.
                # A weekly report must not override a later observed answer.
                observed = True if report and topic not in roster.get("quiet_pending", ()) else None
                if source.get("bucket") == bucket:
                    observed = not source.get("quiet")
                card["quiet"] = is_quiet_pending(conn, topic, self.week, info, opinions.get(topic),
                                                active=observed)
            if bucket in weekly_roster.RECURRING:
                card.update(agenda_status.describe(conn, topic, self.week, dict(info, bucket=bucket),
                                                   opinions.get(topic), execution=card.get("execution"),
                                                   pending_quiet=card.get("quiet"), meetings=meetings))
                if bucket == "pending" and not card["review_optional"]:
                    card["quiet"] = False
            if card.get("stale"):
                hint = ("本次跟帖不完整，展示上次完整内容，请核对原帖。" if card.get("latest_op_floor")
                        else "本次跟帖不完整，尚无可用的完整内容，请核对原帖。")
                card.update(agenda_label="跟帖待核对", agenda_hint=hint, overdue_7d=False)
            if report:
                card["weekly"] = report
            groups[bucket].append(card)
        return dict(week=self.week, items=groups)


def topics(agenda):
    return [item["post_id"] for bucket in BUCKETS for item in agenda["items"][bucket]]
