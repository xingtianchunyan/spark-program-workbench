"""A single, week-scoped queue for the web app, sidebar, meeting and roster.

A project stage and a vote are different facts. A candidate enters through a
current source or an actual committee review, never an archived AI opinion.
"""
import json
import re

from . import agenda_rounds, execution_signals, live_meeting, weekly_roster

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


class Agenda:
    def __init__(self, week, refreshed, classified, weekly, selections):
        self.week = week
        self.cached = weekly_roster.current_agenda(week, refreshed or {})
        self.board = classified
        self.stages = stages(classified)
        self.weekly = {str(r["topic_id"]): r for r in weekly if r["bucket"] in agenda_rounds.BUCKETS}
        self.selections = selections
        self.index_cards()

    def index_cards(self):
        """Execution assessment may replace the active In-Progress list during sync."""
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
        """Capture quiet projects for minutes without scheduling a discussion."""
        cards = {topic: dict(bucket="pre_review", title=title) for topic, title in self.selections.items()}
        for topic, row in self.weekly.items():
            cards[topic] = dict(bucket=row["bucket"], title=row.get("title"))
        for topic, signal in self.cached.get("applicant_updates", {}).items():
            if signal.get("bucket") in BUCKETS:
                cards[str(topic)] = dict(signal)
        for topic, row in self.live.items():
            cards[topic] = {**cards.get(topic, {}), **row}
        for phase in weekly_roster.RECURRING:
            for post in self.board.get(phase) or []:
                cards.setdefault(str(post["id"]), dict(bucket=phase, title=post.get("title")))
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
            if not TOPIC.fullmatch(topic):
                continue
            info = rounds.get(topic, {})
            report = self.weekly.get(topic)
            source = self.live.get(topic, {})
            bucket = self.stages.get(topic) or info.get("bucket") or active.get(topic) or (
                report["bucket"] if report else "pre_review")
            if bucket not in groups:
                continue
            if topic not in frozen:
                if bucket == "pre_review" and info.get("prior_publication"):
                    continue
                if (bucket == "in_progress" and not opinions.get(topic) and not info.get("execution_override")
                        and execution_signals.describe(conn, topic, self.week, meetings=meetings).get("quiet")):
                    continue
            title = (source.get("title") or info.get("title") or (report or {}).get("title")
                     or self.selections.get(topic) or "#" + topic)
            card = dict(source, post_id=topic, title=title, bucket=bucket)
            if report:
                card["weekly"] = report
            groups[bucket].append(card)
        return dict(week=self.week, items=groups)


def topics(agenda):
    return [item["post_id"] for bucket in BUCKETS for item in agenda["items"][bucket]]
