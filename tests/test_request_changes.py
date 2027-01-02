"""Offline applicant-only projections. No committee decision or transfer is inferred."""
import unittest

from test_review_requests import index, observe, post, replay


# https://talk.nervos.org/t/10644/30 — add a synthetic review request, amounts
# and follow-ups to the Tranfr excerpt to model two matters on the same floor.
MIXED = ("Tranfr: Project Completion Report\nPlease review the final delivery.\n"
         "@xingtianchunyan requesting remaining milestone payment of 20,000 CKB. Thank you.")
CORRECTION = "请款金额改为 30,000 CKB。"


def rows(*posts):
    return index(replay(observe(*posts)))


class RequestChanges(unittest.TestCase):
    def test_meternet_holdback_is_not_another_payout(self):
        # https://talk.nervos.org/t/11041/19 and /23. No reply target assumed.
        result = rows(
            post(19, "I’d like to request the final installment (40%, 232,280 CKB), to the same address as before."),
            post(23, "Could the technical part be released, with the $80 user-feedback portion held back?"))
        self.assertEqual(result[19]["pending_change"], "23")
        self.assertEqual(result[23]["change_type"], "clarify")
        self.assertNotIn("payment", result[23].get("matters", {}))

    def test_successive_corrections_only_replace_the_payment(self):
        initial = post(30, MIXED), post(31, CORRECTION)
        result = rows(*initial)
        self.assertEqual(result[30]["matters"], {"payment": "handled", "review": "open"})
        self.assertEqual(result[31]["origin_floor"], "30")
        self.assertEqual(result[31]["matters"], {"payment": "open"})
        amended = rows(*initial, post(32, "请款金额更正为 35,000 CKB。", reply=31))
        self.assertEqual(amended[30]["matters"], result[30]["matters"])
        self.assertEqual(amended[31]["matters"]["payment"], "handled")
        self.assertEqual(amended[32]["origin_floor"], "31")
        self.assertEqual(amended[32]["matters"], {"payment": "open"})

    def test_two_requests_need_a_target(self):
        initial = post(5, "申请第二笔请款 20,000 CKB。"), post(8, "请拨付第三笔款 50,000 CKB。")
        ambiguous = rows(*initial, post(9, CORRECTION))
        for n in (5, 8):
            self.assertNotEqual(ambiguous[n]["matters"]["payment"], "handled")
        self.assertNotIn("payment", ambiguous[9].get("matters", {}))
        directed = rows(*initial, post(9, CORRECTION, reply=5))
        self.assertEqual(directed[5]["matters"]["payment"], "handled")
        self.assertEqual(directed[8]["matters"]["payment"], "open")
        self.assertEqual(directed[9]["origin_floor"], "5")
        self.assertEqual(directed[9]["matters"], {"payment": "open"})

    def test_evidence_for_active_review_does_not_move_payment(self):
        result = rows(post(30, MIXED), post(31, "补充材料：增加测试录像。", reply=30))
        self.assertEqual(result[31]["origin_floor"], "30")
        self.assertEqual(result[31]["matters"], {"review": "open"})
        self.assertEqual(result[30]["matters"]["payment"], "open")

    def test_same_amount_next_installment_is_independent_even_when_replying(self):
        result = rows(post(5, "申请第二笔请款 20,000 CKB。"), post(8, "请拨付第三笔款 20,000 CKB。", reply=5))
        for n in (5, 8):
            self.assertEqual(result[n]["matters"], {"payment": "open"})
            self.assertFalse(result[n].get("origin_floor") or result[n].get("pending_change"))

    def test_only_applicant_requests_change_payments(self):
        correction = post(31, CORRECTION, reply=30)
        for follow in (post(31, "设备预算改为 30,000 CKB。", reply=30), post(31, "收到，谢谢！", reply=30),
                       post(31, "已收到之前的 30,000 CKB，谢谢！", reply=30),
                       dict(correction, username="observer"), post(31, CORRECTION, committee=True, reply=30),
                       dict(correction, cooked=f"<aside>{CORRECTION}</aside>谢谢！")):
            with self.subTest(follow=follow):
                result = rows(post(30, MIXED), follow)
                self.assertEqual(result[30]["matters"], {"review": "open", "payment": "open"})
                self.assertFalse(result[30].get("pending_change"))
                self.assertNotIn("payment", result.get(31, {}).get("matters", {}))

    def test_amount_language_and_unrelated_amounts(self):
        for text in ("请款金额由 20,000 CKB 调整至 30,000 CKB。",
                     "第 30 楼金额更正为 30,000 CKB。", "本次申请金额改为 30,000 CKB。",
                     "更正一下，请款金额是 30,000 CKB。",
                     "I am revising my payment request to 30,000 CKB.",
                     "I corrected my payment request to 30,000 CKB.",
                     "Please update my payment request from 20,000 CKB to 30,000 CKB.",
                     "The payment amount should be 30,000 CKB instead of 20,000 CKB."):
            with self.subTest(text=text):
                result = rows(post(30, MIXED), post(31, text))
                self.assertEqual(result[30]["replaced_by"], {"payment": "31"})
                self.assertEqual(result[31]["change_type"], "replace")
        for text in ("请款金额不变，保证金改为 30,000 CKB。", "请款金额不改为 30,000 CKB。",
                     "请款地址改为新地址，原金额 20,000 CKB 不变。", "不需要调整请款金额，仍是 20,000 CKB。"):
            with self.subTest(text=text):
                result = rows(post(30, MIXED), post(31, text, reply=30))
                self.assertFalse(result[30].get("replaced_by") or result[30].get("pending_change"))
                self.assertNotIn("payment", result.get(31, {}).get("matters", {}))

    def test_weekly_heading_is_not_a_correction(self):
        # https://talk.nervos.org/t/11218/16 (heading), synthetic request body.
        text = "Week 2 update: ShareCut (26 Dec–2 Jan), and second installment request\nPlease release 40%."
        result = rows(post(30, MIXED), post(31, text))
        self.assertFalse(result[31].get("change_type"))
        self.assertEqual(result[30]["matters"]["payment"], "open")
        self.assertEqual(result[31]["matters"]["payment"], "open")

    def test_clarification_then_correction(self):
        result = rows(post(30, MIXED), post(31, "请款金额能否改为 30,000 CKB？", reply=30),
                      post(32, CORRECTION, reply=30))
        self.assertEqual(result[31]["status"], "handled")
        self.assertEqual(result[30]["replaced_by"], {"payment": "32"})
        self.assertNotIn("pending_change", result[30])
        self.assertEqual(result[32]["origin_floor"], "30")

    def test_conflicting_targets_do_not_move_any_vote(self):
        result = rows(post(5, "申请第二笔请款 20,000 CKB。"), post(8, "请拨付第三笔款 50,000 CKB。"),
                      post(9, "第 5 楼请款金额改为 30,000 CKB。", reply=8))
        self.assertEqual(result[9]["change_type"], "clarify")
        self.assertEqual([result[n]["pending_change"] for n in (5, 8)], ["9", "9"])

    def test_named_supplement_and_courtesy_are_not_new_claims(self):
        result = rows(post(30, MIXED), post(31, "补充材料：补交第30楼的验收证明。"), post(32, "谢谢！"))
        self.assertEqual(result[30]["replaced_by"], {"review": "31"})
        self.assertEqual(result[31]["origin_floor"], "30")
        self.assertNotIn(32, result)

    def test_repeated_pointer_follows_the_payment_without_changing_delivery(self):
        result = replay(observe(post(30, MIXED), post(31, CORRECTION, reply=30),
                                post(32, "请款金额更正为 32,000 CKB。", reply=30)))
        self.assertEqual(result["request_floor"], "30")
        self.assertEqual(index(result)[31]["replaced_by"], {"payment": "32"})
        self.assertEqual(index(result)[32]["origin_floor"], "31")
        self.assertEqual(index(result)[30]["matters"]["review"], "open")

    def test_amendment_replying_to_an_unmatched_committee_comment_is_not_safe_to_approve(self):
        result = rows(post(30, MIXED), post(31, "请确认本次请款金额。", committee=True, reply=30),
                      post(32, CORRECTION, reply=31))
        self.assertEqual(result[30]["pending_change"], "32")
        self.assertEqual(result[32]["change_type"], "clarify")
        self.assertNotIn("payment", result[32]["matters"])
