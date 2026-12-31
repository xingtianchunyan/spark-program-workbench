"""Replay a deliberately disputed classification on public Tranfr material, locally."""
import json
import unittest

import test_matters_replay as replay
from test_matters_replay import A, B, C, HOST, TRANFR, subject, tranfr_posts, cell


class Correction(unittest.TestCase):
    def setUp(self):
        self.m = replay.MatterReplay()
        self.addCleanup(self.m.doCleanups)
        self.m.setUp()
        self.f = self.m.f
        self.f.when = "2026-12-29T07:00:00+00:00"
        # Preserve four independent one-time-code logins, and give the three
        # bound voters the same team role as a production wallet-only login.
        with self.f.store.transaction() as db:
            self.assertEqual(db.execute(
                "UPDATE users SET role='operator' WHERE forum_username IN (?,?,?)", (A, B, C)).rowcount, 3)

        self.posts = tranfr_posts()
        # Include the applicant's actual question from talk.nervos.org/t/10644/22
        if "Does this match what you had in mind?" not in self.posts[21]["cooked"]:
            self.posts[21]["cooked"] += " Does this match what you had in mind?"

    def mark(self, who, state=None, *, undo=False, floor=22, code=200):
        return self.m.act(who, "restore_question" if undo else "dismiss_question",
                          state or self.m.view(who)["matters"], code, floor=floor)

    def test_scoped_reversible_audited_and_payment_untouched(self):
        self.m.load_tranfr(self.posts)
        self.m.ballot(C, subject(self.m.view(C), "payment", 30), "同意拨款", "模拟独立意见")
        before = self.m.view(B)
        self.mark(A, floor=30, code=409)
        self.mark(A, floor=True, code=400)
        self.mark(A)
        self.mark(B, before["matters"], code=409)
        self.m.act(B, "propose", self.m.view(B)["matters"], 409, floor=22, kind="question")
        for who in (A, B, C, HOST):
            view = self.m.view(who)
            self.assertEqual(view["execution"]["request_floor"], "30")
            self.assertNotIn("22/question", [item["id"] for item in view["matters"]["items"]])
            self.assertEqual(subject(view, "payment", 30)["votes"], {"同意拨款": 1})
            mark = next(c for c in view["matters"]["question_corrections"] if c["floor"] == 22)
            self.assertTrue(mark["dismissed"])
            self.assertEqual(mark["actor"], A)
        self.f.call(B, cell.OPINIONS, dict(topic_id=TRANFR, week=cell.WEEK, number=before["number"],
            material=before["material"], review_scene=before["execution"]["scene"],
            decision="通过评审", note="过期提交"), 409)
        restored = self.mark(HOST, undo=True)
        self.assertEqual(subject(restored, "question", 22)["votes"], {})
        self.mark(B, before["matters"], code=409)
        rows = self.f.store.query("SELECT actor,details_json FROM audit_events WHERE action LIKE 'review_matter_%question' ORDER BY rowid")
        self.assertEqual([r["actor"] for r in rows], [A, HOST])
        self.assertEqual([json.loads(r["details_json"])["dismissed"] for r in rows], [True, False])
        self.m.no_formal_decision()

    def test_edited_floor_reopens_and_viewer_cannot_correct(self):
        self.m.load_tranfr(self.posts)
        prior = self.m.view(B)["matters"]
        with self.f.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE forum_username=?", (B,))
        self.mark(B, prior, code=403)
        self.mark(A)
        self.f.when = "2026-12-29T10:00:00+00:00"
        self.posts[21].update(updated_at="2026-12-29T09:00:00Z", cooked="请问委员会能否确认这次的交付时间？")
        self.m.load_tranfr(self.posts)
        refreshed = self.m.view(C)
        self.assertEqual(subject(refreshed, "question", 22)["votes"], {})
        self.mark(A, undo=True, code=409)

    def test_open_question_dismissal_does_not_turn_into_a_vote(self):
        self.m.load_tranfr(self.posts[:22])
        view = self.m.view(C)
        self.assertEqual(view["execution"]["request_floor"], "22")
        url = "/api/committee-tasks?contract=v1"
        for who in (A, B, C):
            self.assertFalse(any(row["topic_id"] == TRANFR for row in self.f.call(who, url)["tasks"]["vote"]))
        row, = [r for r in self.f.call(HOST, url)["tasks"]["followup"] if r["topic_id"] == TRANFR]
        self.assertEqual(row["missing"], [])
        dismissed = self.mark(C)
        self.assertNotEqual(dismissed["execution"]["request_floor"], "22")
        self.assertEqual(dismissed["votes"], {})
        self.assertEqual(self.mark(A, undo=True)["execution"]["request_floor"], "22")
        self.m.no_formal_decision()
