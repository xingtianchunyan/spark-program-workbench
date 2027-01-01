"""Replay public Talk posts in four local sessions. Corrections and ballots are fictional."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from threading import Barrier
import unittest
from unittest.mock import patch

import test_matters_replay as replay
import test_review_thread as thread
from spark_web import execution_signals, forum_intake, legacy, server
from spark_web.request_rehearsal import Rehearsal
from spark_web.storage import ReviewConflict


HOST, A, B, C = replay.HOST, replay.A, replay.B, replay.C
WEEK = replay.cell.WEEK
PAYMENT = "30/payment"
REASON = "模拟核对，未改变正式判断"


class RequestRehearsal(unittest.TestCase):
    def setUp(self):
        fixture = thread.ReadThread()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.f, self.m, self.snapshot = fixture.f, fixture.m, fixture.snapshot
        self.lab = Rehearsal()

    def preview(self, actor=HOST, subject=PAYMENT):
        with self.f.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            return self.lab.preview(conn, self.m.topic, WEEK, actor, self.f.when, subject)

    def record(self, preview, actor=HOST, subject=PAYMENT):
        with self.f.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            return self.lab.record(conn, self.m.topic, WEEK, actor, self.f.when, subject,
                                   version=preview["version"], action=preview["action"], reason=REASON)

    def home(self, actor):
        tasks = self.f.call(actor, "/api/committee-tasks?contract=v1")["tasks"]
        groups = [g for g in ("vote", "waiting", "followup") for item in tasks[g]
                  if item["topic_id"] == self.m.topic and item["kind"] == "vote"]
        self.assertLessEqual(len(groups), 1)
        return groups[0] if groups else None

    def test_three_acceptances_survive_payment_only_rehearsal_and_undo(self):
        # SPARK_TRANFR_TOPIC supplies the actual #1–30 capture. The applicant DID
        # request funds in #30. Deliberately dispute it here to test isolation.
        self.m.load_tranfr()
        for who in (A, B, C):
            view = self.m.view(who)
            self.f.call(who, replay.cell.OPINIONS, dict(
                topic_id=self.m.topic, week=WEEK, number=view["number"], material=view["material"],
                review_scene=view["execution"]["scene"], decision="通过评审", note="模拟只验收交付"))
        original = self.m.view(HOST)
        self.assertEqual(original["votes"], {"通过评审": 3})
        delivery, = [r["id"] for r in original["matters"]["items"] if r["primary"]]
        self.assertIn(delivery, ("30/final", "30/milestone"))
        homes = {who: self.home(who) for who in self.f.sessions}
        agenda = self.f.call(HOST, "/api/business-records")["agenda"]["items"]["in_progress"]
        card, = [row for row in agenda if str(row["post_id"]) == self.m.topic]
        baseline = self.snapshot()
        proposal = self.preview()
        before, after = proposal["before"], proposal["after"]
        self.assertEqual(proposal["action"], "dismiss")
        self.assertEqual(before["home"], homes)
        self.assertEqual(before["meeting"]["agenda_label"], card["agenda_label"])
        self.assertIn(delivery, before["meeting"]["subjects"])
        self.assertIn(PAYMENT, before["meeting"]["subjects"])
        self.assertNotIn("10/payment", before["meeting"]["subjects"])  # #10 compares grant amounts.
        self.assertCountEqual(after["meeting"]["subjects"],
                              [k for k in before["meeting"]["subjects"] if k != PAYMENT])
        self.assertCountEqual(before["pending"][PAYMENT], [A, B, C])
        self.assertNotIn(PAYMENT, after["pending"])
        for who in (A, B, C):
            self.assertEqual(before["home"][who], "vote")
            self.assertIsNone(after["home"][who])
        event = self.record(proposal)
        self.assertEqual((event["actor"], event["at"], event["action"], event["reason"]),
                         (HOST, self.f.when, "dismiss", REASON))
        self.assertFalse(event["previous"])
        with self.assertRaises(ReviewConflict):
            self.record(proposal)
        # The normal HTTP projections must not see even a temporary suppression.
        for who in self.f.sessions:
            self.assertEqual(self.home(who), homes[who])
            self.assertEqual(self.m.view(who)["items"], original["items"])
        restore = self.preview()
        self.assertEqual(restore["action"], "restore")
        self.assertEqual((restore["before"], restore["after"]), (after, before))
        undone = self.record(restore)
        self.assertEqual(undone["previous"], event["id"])
        self.assertNotEqual(undone["id"], event["id"])
        self.assertEqual(self.preview()["before"], before)
        with self.assertRaises(ReviewConflict):
            self.record(proposal)  # Undo must not make an old version valid again.
        self.assertEqual(baseline, self.snapshot())

    def test_racing_previews_append_only_once(self):
        self.m.load_tranfr()
        baseline = self.snapshot()
        previews = {who: self.preview(who) for who in (A, B)}
        gate = Barrier(2, timeout=5)

        def compete(who):
            gate.wait()
            try:
                return self.record(previews[who], who)
            except ReviewConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            winners = [event for event in pool.map(compete, (A, B)) if event]
        self.assertEqual(len(winners), 1)
        undo = self.preview(C)
        self.assertEqual(undo["action"], "restore")
        self.assertEqual(self.record(undo, C)["previous"], winners[0]["id"])
        self.assertEqual(baseline, self.snapshot())

    def test_new_independent_vote_blocks_both_old_and_fresh_corrections(self):
        self.m.load_tranfr()
        old = self.preview()
        self.m.ballot(B, replay.subject(self.m.view(B), "payment", 30), "同意拨款", "模拟独立意见")
        baseline = self.snapshot()
        with self.assertRaises(ReviewConflict):
            self.record(old)
        with self.assertRaises(ReviewConflict):
            self.preview()
        self.assertEqual(replay.subject(self.m.view(A), "payment", 30)["votes"], {"同意拨款": 1})
        self.assertEqual(baseline, self.snapshot())

    def test_edit_cannot_inherit_a_dismissal_or_restore_the_old_source(self):
        posts = replay.tranfr_posts()
        self.m.load_tranfr(posts)
        self.record(self.preview())
        undo = self.preview()
        self.f.when = "2026-12-29T09:00:00+00:00"
        posts[-1].update(updated_at="2026-12-29T08:10:00Z",
                         cooked=posts[-1]["cooked"] + "<p>Simulated edit: please pay 500 CKB.</p>")
        self.m.load_tranfr(posts)
        baseline = self.snapshot()
        with self.assertRaises(ReviewConflict):
            self.record(undo)
        self.assertEqual(self.preview()["action"], "dismiss")
        self.assertEqual(baseline, self.snapshot())

    def test_paymod_receipt_with_simulated_incorrect_classification(self):
        # Actual acknowledgement at https://talk.nervos.org/t/11421/6, not a new claim.
        # Only the classification is deliberately wrong in this disposable copy.
        path = os.getenv("SPARK_PAYMOD_TOPIC")
        receipt = "I confirm that I have received the first installment"
        if path:
            source = json.loads(Path(path).read_text(encoding="utf-8"))
        else:
            ids = [28051, 28389, 28402, 28453, 28454, 28688]
            rows = [dict(topic_id=11421, post_number=n, id=i, hidden=True)
                    for n, i in zip((1, 3, 4, 5, 6, 7), ids)]
            for row, at, body in [(rows[0], "2026-12-04T00:24:38.854Z", "PayMOD"),
                                  (rows[4], "2026-12-18T17:05:07.077Z", receipt + " (20%, 76,923 CKB"),
                                  (rows[5], "2026-12-24T14:04:39.306Z", "Week 1 (M1) progress update")]:
                row.update(hidden=False, username="hardik", cooked=body, created_at=at)
            source = dict(id=11421, posts_count=6, highest_post_number=7,
                          post_stream=dict(stream=ids, posts=rows))
        posts = source["post_stream"]["posts"]
        acknowledgement, = [p for p in posts if p["post_number"] == 6]
        self.assertEqual((source["id"], acknowledgement["id"]), (11421, 28454))
        self.assertIn(receipt, acknowledgement["cooked"])
        real = execution_signals._intent
        self.assertNotIn("payment", real(execution_signals.applicant_text(acknowledgement))[0])

        def misread(text, **kwargs):
            return (["payment"], receipt) if receipt in text else real(text, **kwargs)

        self.m.topic = "11421"
        card = dict(id=11421, title="PayMOD", url="https://talk.nervos.org/t/11421", author="hardik")
        board = dict(classified=dict(in_progress=[card], spark_program={}))
        self.enterContext(patch.object(legacy, "load_cache", return_value=board))
        with patch.object(execution_signals, "_intent", misread):
            forum_intake.capture(self.f.store, card, source, self.f.when)
            refreshed, snapshots, observations, history = legacy.collect_known_posts(
                board["classified"], lambda _: posts, self.f.when, {})
            updates = refreshed["applicant_updates"]
            self.enterContext(patch.multiple(legacy, _MEETING_ITEMS=refreshed, _APPLICANT_SNAPSHOT=snapshots,
                                             _TOPIC_SNAPSHOT=(updates, history),
                                             _EXECUTION_SNAPSHOT=(updates, observations)))
            server._sync_agenda(refreshed)
        baseline = self.snapshot()
        proposal = self.preview(subject="6/payment")
        self.assertIn("6/payment", proposal["before"]["meeting"]["subjects"])
        self.assertNotIn("6/payment", proposal["after"]["meeting"]["subjects"])
        self.assertTrue(proposal["after"]["meeting"]["primary_review_required"])
        self.assertEqual(baseline, self.snapshot())

    def test_simulated_change_in_real_thread_is_separate_from_payment(self):
        # Deliberately model two edits, not assertions about the applicant.
        posts = replay.tranfr_posts()
        for kind, wording, hour in (("extension", "I request an extension of the deadline.", "08"),
                                    ("scope", "I request a scope change.", "09")):
            self.f.when = "2026-12-29T" + hour + ":30:00+00:00"
            posts[21].update(updated_at="2026-12-29T" + hour + ":00:00Z", cooked=wording)
            self.m.load_tranfr(posts)
            subject = "22/" + kind
            original = self.snapshot()
            preview = self.preview(A, subject)
            self.assertIn(subject, preview["before"]["pending"])
            self.assertNotIn(subject, preview["after"]["pending"])
            self.assertIn(PAYMENT, preview["after"]["pending"])
            self.record(preview, A, subject)
            undo = self.preview(C, subject)
            self.assertEqual(undo["action"], "restore")
            self.assertEqual(undo["after"], preview["before"])
            self.record(undo, C, subject)
            self.assertEqual(original, self.snapshot())

    def test_unknown_or_disabled_identity_and_missing_reason_fail_closed(self):
        self.m.load_tranfr()
        with self.assertRaises(PermissionError):
            self.preview("visitor")
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE users SET enabled=0 WHERE forum_username=?", (B,))
        with self.assertRaises(PermissionError):
            self.preview(B)
        prior = self.preview(A)
        with self.f.store.read_snapshot() as conn, self.assertRaises(ValueError):
            self.lab.record(conn, self.m.topic, WEEK, A, self.f.when, PAYMENT,
                            version=prior["version"], action="dismiss", reason=" ")
        self.assertEqual(self.lab.history, [])

    def test_manual_decision_also_blocks_rehearsal(self):
        self.m.load_tranfr()
        original = self.preview()
        resolution = dict(main_post_url="https://talk.nervos.org/t/10644", round="1", decision="同意拨款")
        meeting = dict(id="simulated", date="2026-12-28", resolutions=[resolution])
        with patch.object(legacy, "decision_meetings", return_value=[meeting]):
            with self.assertRaises(ReviewConflict):
                self.record(original)
            with self.assertRaises(ReviewConflict):
                self.preview()
        self.assertEqual(self.lab.history, [])
