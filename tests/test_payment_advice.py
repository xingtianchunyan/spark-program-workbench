"""Real Tranfr #10644/30. All member actions, edits and suggested amounts are simulated."""
import unittest

import test_matters_replay as replay
from test_matters_replay import A, B, C, HOST, subject


def suggestion(amount, currency="CKB"):
    return dict(suggested_amount=amount, suggested_currency=currency)


class AdvisoryPayments(unittest.TestCase):
    def setUp(self):
        self.t = replay.MatterReplay()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()
        self.posts = replay.tranfr_posts()
        self.t.load_tranfr(self.posts)

    def payment(self, who):
        return subject(self.t.view(who), "payment", 30)

    def vote(self, who, item, decision="同意拨款", code=200, **extra):
        return self.t.act(who, "vote", item, code, id=item["id"], decision=decision,
                          note="模拟的个人建议", **extra)

    def test_advice_is_separate_from_the_ballot_and_never_settles(self):
        first, second, third = (self.payment(who) for who in (A, B, C))
        self.vote(A, first, **suggestion("20,000.00000001"))
        self.vote(B, second, **suggestion("20，000.00000001"))
        self.vote(C, third)
        for who in (A, B, C, HOST):
            item = self.payment(who)
            self.assertEqual(item["votes"], {"同意拨款": 3})
            self.assertFalse(item["suggestion_conflict"])
            self.assertEqual(item["suggestion_missing"], 1)
            by_user = {row["username"]: row for row in item["items"]}
            self.assertEqual(by_user[A]["suggested_amount"], "20000.00000001")
            self.assertNotIn("suggested_amount", by_user[C])
        self.vote(B, self.payment(B), **suggestion("20000"))
        self.assertTrue(self.payment(HOST)["suggestion_conflict"])
        self.vote(A, self.payment(A), **suggestion("20000", "USD"))
        item = self.payment(HOST)
        self.assertTrue(item["suggestion_conflict"])
        self.assertCountEqual([v["username"] for v in item["history"]], [A, B])
        self.assertEqual(self.t.view(HOST)["votes"], {})
        self.t.no_formal_decision()

    def test_legacy_save_preserves_amount_and_removal_is_explicit(self):
        old = self.payment(A)
        self.vote(A, old, **suggestion("10.50", "USD"))
        self.vote(A, old, code=409)
        self.vote(A, self.payment(A))
        current = self.payment(A)
        self.assertEqual(current["items"][0]["suggested_amount"], "10.5")
        self.assertEqual(current["items"][0]["suggested_currency"], "USD")
        self.vote(A, current, "暂缓拨款", 409)
        self.vote(A, current, "暂缓拨款", **suggestion("", ""))
        item = self.payment(B)
        self.assertEqual(item["votes"], {"暂缓拨款": 1})
        self.assertNotIn("suggested_amount", item["items"][0])
        self.assertEqual(item["history"][-1]["suggested_amount"], "10.5")
        self.t.no_formal_decision()

    def test_actor_kind_action_and_exact_amount(self):
        host = self.payment(HOST)
        self.vote(HOST, host, code=403, **suggestion("10"))
        self.vote(HOST, host, "", 403, **suggestion("10"))
        self.vote(HOST, host, "")
        current = self.payment(A)
        for extra in [dict(suggested_amount="10"), dict(suggested_currency="CKB"),
                      suggestion("", "USD"), suggestion("1", ""), suggestion("1", "EUR"),
                      suggestion("0.001", "USD"), suggestion("1.234567891"),
                      *(suggestion(v) for v in [None, False, 42, [], {}, "-5", "0.00", "+2", "1e6", "1,02",
                                               "0.", "NaN", "Infinity", "１", "1%", "5" * 500])]:
            with self.subTest(extra=extra):
                self.vote(A, current, code=400, **extra)
        for decision in ("", "暂缓拨款", "待补充说明"):
            self.vote(A, current, decision, 400, **suggestion("10"))
        proposed = self.t.act(A, "propose", self.t.view(A)["matters"], kind="extension", floor=30)
        extension = subject(proposed, "extension", 30)
        self.vote(A, extension, "同意延期", 400, **suggestion("10"))
        self.assertEqual(self.payment(A)["votes"], {})
        self.t.no_formal_decision()

    def test_material_change_does_not_carry_an_old_suggestion(self):
        self.vote(A, self.payment(A), **suggestion("100"))
        self.vote(B, self.payment(B), **suggestion("150"))
        stale = self.payment(A)
        self.t.f.when = "2026-12-29T07:00:00+00:00"
        self.posts[-1]["updated_at"] = "2026-12-29T06:30:00+00:00"
        self.posts[-1]["cooked"] += "<p>模拟改帖，请拨付 200 CKB。</p>"
        self.t.act(C, "discover", self.t.view(C)["matters"])
        self.vote(A, stale, code=409, **suggestion("175"))
        changed = self.payment(A)
        self.assertFalse(changed["votes"])
        self.assertFalse(changed["suggestion_conflict"])
        self.assertTrue(all(r["needs_review"] for r in changed["items"]))
        self.vote(A, changed, code=409)
        self.vote(A, changed, **suggestion("", ""))
        self.assertEqual(self.payment(B)["suggestion_missing"], 1)
        self.t.no_formal_decision()
