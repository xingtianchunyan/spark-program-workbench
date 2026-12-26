"""Test every three-member ballot, including abstentions and both leaning directions."""
from collections import Counter
import hashlib
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest

from spark_web import meeting_agenda as agenda, meeting_drafts as drafts
from spark_web.storage import Store


WEEK = "2026-12-09"
VOTERS = ("hanssen", "yixiu.ckbfans.bit", "zz_tovarishch")
VOTES = {"通过": "通过", "待定": "待定", "拒绝": "拒绝", "待定 · 偏拒绝": "拒绝", "拒绝 · 偏 Pending": "待定"}


def resolve(snapshot):
    return drafts.resolve_draft_inputs({}, dict(tags=[]), {"posts": []}, batch=True,
                                       initial_review=True, opinions=snapshot)


class VoteLeaningTests(unittest.TestCase):
    def test_all_three_member_ballots(self):
        self.assertEqual(agenda.BALLOTS, VOTES)
        totals = Counter()
        for choices in product(["", *VOTES], repeat=3):
            with self.subTest(choices=choices):
                rows = [dict(username=u, decision=d, note="") for u, d in zip(VOTERS, choices)]
                rows.append(dict(username="xingtianchunyan", decision="通过", note="倾向通过"))
                snapshot = agenda.opinion_snapshot(WEEK, rows)
                counts = Counter(VOTES[d] for d in choices if d)
                expected = next((k for k, n in counts.items() if n >= 2), "")
                totals[expected] += 1
                self.assertEqual(snapshot["votes"], dict(counts))
                self.assertEqual(agenda.ballot_summary(snapshot["items"])["majority"], expected)
                self.assertEqual(snapshot["confirmed_majority"], bool(expected))
                if expected:
                    with self.assertRaisesRegex(drafts.DraftNeedsConfirmation, "缺少可公开的理由"):
                        resolve(snapshot)
                    supporter = next(row for row in rows if VOTES.get(row["decision"]) == expected)
                    supporter["note"] = "本次提交的里程碑验证材料与预算需要对照核验。"
                    plan = resolve(agenda.opinion_snapshot(WEEK, rows))
                    self.assertEqual(plan["formal_decision"], expected)
                    self.assertFalse(plan["formal_wording"])
                else:
                    with self.assertRaises(drafts.CommitteeReviewConfirmation):
                        resolve(snapshot)
        self.assertEqual(totals, {"": 88, "待定": 56, "拒绝": 56, "通过": 16})

    def test_legacy_fingerprint_and_wording(self):
        for choice, counted in [("拒绝 · 可重提", "拒绝"), ("待定 · 需补证", "待定")]:
            rows = [dict(username=u, decision=choice, note="旧意见") for u in VOTERS[:2]]
            old = json.dumps([WEEK, rows], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            snapshot = agenda.opinion_snapshot(WEEK, rows)
            self.assertEqual(snapshot["fingerprint"], hashlib.sha256(old.encode()).hexdigest())
            self.assertEqual(snapshot["votes"], {counted: 2})
            self.assertEqual(resolve(snapshot)["formal_wording"], choice)

    def test_minutes_and_writing_after_change_of_vote(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(path=Path(tmp) / "fixture.db")

            def vote(i, choice):
                store.save_meeting_opinion("123", WEEK, VOTERS[i], choice, "具体原因", agenda_title="Title")
            vote(0, "待定 · 偏拒绝")
            vote(1, "拒绝")
            snapshot = agenda.opinion_snapshot(WEEK, store.meeting_opinions("123", WEEK))
            prompt = agenda.opinion_prompt(snapshot, formal_decision="拒绝")
            self.assertNotIn("偏拒绝", prompt)
            self.assertIn("禁止邀请", prompt)
            vote(1, "拒绝 · 偏 Pending")
            vote(2, "待定")
            self.assertEqual([r["outcome"] for r in store.query("SELECT outcome FROM async_minutes ORDER BY id")],
                             ["拒绝", "", "待定"])
            self.assertEqual(len(store.meeting_opinions("123", WEEK)), 3)
