"""Matter-specific evidence. Real Talk windows, with member actions and corruption simulated."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_lifecycle_replay as replay
from spark_web import (agenda_rounds, forum_intake, grant_history, mcp_history, review_calendar,
                       review_evidence, review_thread, storage)
from tools import source_archive, source_talk


TOPIC, WEEK = replay.cell.TOPIC, replay.cell.WEEK
AT = "2026-12-29T08:00:00+00:00"
LATER = "2026-12-29T09:00:00+00:00"


def floors(block, kind):
    return [r["floor"] for r in block["items"] if r["kind"] == kind]


class Evidence(unittest.TestCase):
    def setUp(self):
        self.store = storage.Store(Path(self.enterContext(TemporaryDirectory())) / "state.db")

    def capture(self, topic, posts, at=AT):
        data = dict(id=int(topic), post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))
        forum_intake.capture(self.store, data, data, at)

    def adopt(self, topic=TOPIC, floor=23, number=1):
        with self.store.transaction() as conn:
            source = forum_intake.read(conn, topic)
            info = dict(bucket="in_progress", number=number, floor=floor,
                        execution_materials=source["review"]["materials"])
            agenda_rounds.write(conn, topic, WEEK, info)

    def read(self, topic=TOPIC, target="23/final", *, week=WEEK, subject="primary"):
        with self.store.read_snapshot() as db:
            meta, posts = review_thread._read(db, topic)
            meta["personal"] = dict(subject=target)
            return review_evidence.build(db, topic, dict(week=week, subject=subject), meta, posts)

    def test_not_adopted_other_week_and_changed_submission(self):
        posts = replay.cell.source_posts()
        self.capture(TOPIC, posts)
        self.assertEqual(self.read()["items"], [])
        self.adopt()
        self.assertEqual(self.read(week="2026-12-16")["items"], [])
        initial = self.read()
        self.assertEqual(floors(initial, "current_submission"), [23])
        self.assertEqual(floors(initial, "prior_requirement"), [])  # #22 is encouragement
        self.assertTrue(all("text" not in row and "digest" not in row for row in initial["items"]))
        self.adopt(number=2)
        self.assertNotEqual(self.read()["items"][0]["relationship_id"], initial["items"][0]["relationship_id"])
        posts[-1].update(updated_at=LATER, cooked="模拟更新后的交付")
        self.capture(TOPIC, posts, LATER)
        result = self.read()
        self.assertIn("current_submission", result["missing"])
        self.assertIn(23, floors(result, "lead"))

    def test_restricted_stale_and_mcp_fallback_hide_old_locations(self):
        posts = replay.cell.source_posts()
        self.capture(TOPIC, posts)
        self.adopt()
        version = self.read()["items"][0]["revision"]
        posts[-1]["hidden"] = True
        self.capture(TOPIC, posts, LATER)
        hidden = self.read()["items"][0]
        self.assertIsNone(hidden["post_id"])
        self.assertIsNone(hidden["revision"])
        self.assertEqual(hidden["status"], "资料缺失")
        with self.store.transaction() as db:
            review_calendar.put(db, forum_intake.REVIEW_FAILURE + TOPIC, dict(at=LATER, reason="local-only"))
        stale = self.read()
        self.assertFalse(any(i["revision"] for i in stale["items"]))
        self.assertNotIn("local-only", str(stale))
        with self.store.transaction() as db:
            mcp_history.persist_topic(db, TOPIC, "2026-12-29T10:00:00Z", [
                dict(floor=1, at=AT, role="applicant", text="模拟较新缓存")])
        legacy = self.read()
        self.assertNotIn(version, str(legacy))
        self.assertTrue(all(i["kind"] == "lead" for i in legacy["items"]))

    def test_wrong_round_author_number_or_body_cannot_certify_a_grant(self):
        # Fixture assertion about an intentionally altered committee post, not a new grant.
        posts = replay.cell.source_posts()
        self.capture(TOPIC, posts)
        self.adopt()
        with self.store.read_snapshot() as db:
            sample = forum_intake.read(db, TOPIC)["posts"]["22"]
        pin = dict(topic_id=TOPIC, floor=22, post_id=str(sample["post_id"]), label="立项公告",
                   author_digest=storage.checksum(sample["username"]), digest=sample["digest"])
        def use(**changes):
            entry = dict(kind="grant", topics=(TOPIC, "10644"), conflict=False, refs=[dict(pin, **changes)])
            with patch.dict(grant_history.GRANTS, {TOPIC: entry}):
                return self.read()
        self.assertEqual(floors(use(), "original_grant"), [22])
        for changes in (dict(post_id="1"), dict(author_digest="0" * 64), dict(digest="0" * 64),
                        dict(floor=20), dict(topic_id="10644"), dict(label="原申请额")):
            result = use(**changes)
            self.assertIn("original_grant", result["missing"])
            self.assertFalse(any(i["topic_id"] == "10644" for i in result["items"]))

    def test_publication_needs_exact_request_and_scope_and_is_only_a_lead(self):
        self.capture(TOPIC, replay.cell.source_posts())
        self.adopt(floor=20)
        with self.store.transaction() as db:
            digest = forum_intake.read(db, TOPIC)["review"]["materials"]["20"]
            resolution = dict(main_post_url="https://talk.nervos.org/t/11308", request_hash=digest,
                              request_floor="20", round="1", review_scene="progress", decision="肯定与鼓励",
                              internal_note="private-only")
            db.execute("""INSERT INTO review_drafts(topic_id, draft_content, created_at, reply_week, reply_number,
                       published_floor, published_post_id, published_url, basis_json) VALUES(?,?,?,?,?,?,?,?,?)""",
                       (TOPIC, "private-only", AT, WEEK, 1, 22, 28672, "https://talk.nervos.org/t/11308/22",
                        json.dumps(dict(resolution=resolution))))
        result = self.read(target="20/progress")
        self.assertIn(22, floors(result, "lead"))
        self.assertNotIn("private-only", str(result))
        self.assertEqual(floors(result, "prior_requirement"), [])
        self.assertNotIn(22, floors(self.read(target="20/payment", subject="20/payment"), "lead"))
        for change in (dict(round="2"), dict(request_hash="x"), dict(request_floor="19"),
                       dict(main_post_url="https://talk.nervos.org/t/10644")):
            with self.store.transaction() as db:
                db.execute("UPDATE review_drafts SET basis_json=?", (json.dumps(dict(resolution=resolution | change)),))
            self.assertNotIn(22, floors(self.read(target="20/progress"), "lead"))

    def test_replay_public_pins_and_matter_separation(self):
        root = os.getenv("SPARK_PUBLIC_ARCHIVE")
        if root:
            archive = source_archive.Archive(Path(root) / "talk", offline=True)
        for topic, window in (("10644", replay.matters.tranfr_posts), ("10562", replay.sail_capture)):
            if root:
                data = source_talk.collect(archive.fetch, topic)
                self.assertFalse(data["issues"])
                posts = data["post_stream"]["posts"][:30]
            else:
                posts = window() if topic == "10644" else window()["post_stream"]["posts"][:30]
            self.capture(topic, posts)
            self.adopt(topic, 30)
            result = self.read(topic, "30/final")
            payment = self.read(topic, "30/payment", subject="30/payment")
            self.assertNotIn(14, floors(payment, "prior_requirement"))
            self.assertEqual(floors(payment, "effective_change"), [])
            self.assertEqual(payment["clause_candidates"], [])
            self.assertTrue(all(i["subject"] == "30/payment" for i in payment["items"]))
            if root:
                anchors = result["clause_candidates"]
                self.assertEqual([r["floor"] for r in anchors], [14, 14] if topic == "10644" else [24, 27])
                self.assertEqual(len({r["clause_id"] for r in anchors}), 2)
                self.assertTrue(all(r["status"] == "待核实" and "text" not in r for r in anchors))
                with self.store.read_snapshot() as db:
                    _, rows = review_thread._read(db, topic)
                ranges = [rows[r["floor"]]["text"][r["start"]:r["end"]] for r in anchors]
                self.assertEqual(ranges, ["frontend", "SDK"] if topic == "10644"
                                 else ["批准你的延期申请", "希望能邀请你补充面向非技术社区成员的文档"])
                self.assertEqual(floors(result, "original_grant"), [9] if topic == "10644" else [2])
                self.assertEqual(floors(result, "prior_requirement"), [14] if topic == "10644" else [27])
                self.assertEqual(floors(result, "effective_change"), [] if topic == "10644" else [24])
                self.assertEqual(floors(result, "current_submission"), [30] if topic == "10644" else [30, 29])
                self.assertEqual(floors(payment, "current_submission"), [30])
            posts[-1].update(updated_at=LATER, cooked="模拟申请人修订，不自动转移约定")
            self.capture(topic, posts, LATER)
            self.adopt(topic, 30, 2)
            self.assertEqual(floors(self.read(topic, "30/final"), "prior_requirement"), [])
            self.assertFalse(self.read(topic, "30/final")["clause_candidates"])

    def test_http_four_members_keep_selection_and_do_not_mutate(self):
        run = replay.LifecycleReplay()
        self.addCleanup(run.doCleanups)
        run.setUp()
        run.m.load_tranfr()
        f = run.f
        def snapshot():
            with f.store.read_snapshot() as db:
                return list(db.iterdump()), f.fetch.call_count
        baseline = snapshot()
        path = f"/api/meeting-items/thread?topic_id=10644&week={WEEK}"
        views = [f.call(who, path + "&floor=1")["evidence"] for who in f.sessions]
        self.assertEqual(views, [views[0]] * 4)
        self.assertEqual(views[0]["target_floor"], 30)
        primary = views[0]["items"][0]
        self.assertEqual(primary["kind"], "current_submission")
        alternate = f.call(replay.B, path + "&floor=1&subject=30/payment")["evidence"]
        other = alternate["items"][0]
        self.assertEqual(other["revision"], primary["revision"])
        self.assertNotEqual(other["relationship_id"], primary["relationship_id"])
        self.assertEqual(alternate["target_floor"], 30)
        self.assertNotIn("evidence", f.call(replay.B, "/api/meeting-items/thread?topic_id=10644"))
        self.assertEqual(snapshot(), baseline)
