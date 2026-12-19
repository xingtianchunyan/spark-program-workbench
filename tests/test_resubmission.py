import unittest

from spark_web.resubmission import authorization, check_sentences


class AuthorizationTests(unittest.TestCase):
    def test_only_missing_policy_uses_legacy_note(self):
        for note in ("委员会允许申请人重提。", "缺少测试。可以重新申请。", "本轮拒绝，欢迎重新提交。",
                     "You may resubmit the proposal.", "We invite you to reapply."):
            with self.subTest(note=note):
                old = {"decision": "拒绝", "note": note}
                self.assertTrue(authorization(old)[0])
                for policy in ("unspecified", "deny", None, "invalid"):
                    self.assertFalse(authorization(dict(old, resubmission=policy))[0])

    def test_structured_approval_cannot_override_a_public_conflict(self):
        allowed = {"decision": "拒绝", "resubmission": "allow"}
        self.assertTrue(authorization(allowed)[0])
        self.assertTrue(authorization(dict(allowed, note="缺少测试。"))[0])
        self.assertFalse(authorization(dict(allowed, decision="待定"))[0])
        for note in ("不建议重提", "不允许重提", "可以重提。暂不允许重新申请。", "You may not resubmit.",
                     "You may resubmit. We do not invite you to reapply."):
            with self.subTest(note=note):
                ok, reason = authorization(dict(allowed, note=note))
                self.assertFalse(ok)
                self.assertIn("核对", reason)

    def test_uncertain_reported_conditional_or_private_notes_never_authorize(self):
        for note in ("", "不建议重提", "不允许重提", "不能重新申请", "“欢迎重提”", "> 可以重提。",
                     "申请人表示：欢迎重提。", "申请人说：“谢谢。欢迎重提。”", "允许重提。前提是测试通过。",
                     "待确认是否允许重提", "允许重提？", "如果验证通过可以重新提交",
                     "允许修改后重提", "You may resubmit?", "They said ‘you may resubmit’.",
                     "We do not invite you to resubmit.", "If tests pass, you may reapply.",
                     "内部备注：\n可以重提", "没有使用案例。\n**内部备注**：PRIVATE_HINT 可以重新提交。",
                     "Internal only: You may resubmit."):
            with self.subTest(note=note):
                ok, reason = authorization({"note": note})
                self.assertFalse(ok)
                self.assertNotIn("PRIVATE_HINT", reason)


class SentenceTests(unittest.TestCase):
    def test_mixed_reason_and_invitation_do_not_lose_evidence(self):
        for block, expected in [
                ("缺少测试，因此欢迎重提。", "缺少测试。"),
                ("The design is incomplete, but you may resubmit.", "The design is incomplete."),
                ("[[reason]] 缺少验证；请重新提交。\n[[basis:C1]]", "[[reason]] 缺少验证。\n[[basis:C1]]"),
                ("The tests failed; please reapply. [[basis:N2]]", "The tests failed. [[basis:N2]]"),
                ("You may apply again; tests are missing.", "tests are missing."),
                ("欢迎重提；没有核实用户需求。\n[[basis:N1]]", "没有核实用户需求。\n[[basis:N1]]"),
                ("We cannot fund it, but you may resubmit.", "We cannot fund it."),
                ("建议贡献上游。可以重提。", "建议贡献上游。"),
                ("Please contribute upstream. You may resubmit the proposal.", "Please contribute upstream."),
                ("Should you wish to proceed, please provide a demonstration before resubmitting.", ""),
                ("[[suggestion]] We encourage you to reapply.", "")]:
            with self.subTest(block=block):
                self.assertEqual(check_sentences(block, None), expected)

    def test_compound_content_requires_review_when_not_safely_separable(self):
        for block in ("欢迎重提，因为缺少测试。", "建议把代码贡献给已有仓库再重新申请。",
                      "You may resubmit because the tests are missing.",
                      "Please contribute upstream before resubmitting.",
                      "If you fix the failing tests, you may resubmit.", "若验证通过，欢迎重提。",
                      "Tests failed, but if you address these, you may resubmit.",
                      "Please provide a demo, and you may resubmit."):
            with self.subTest(block=block):
                with self.assertRaisesRegex(ValueError, "核对"):
                    check_sentences(block, None)

    def test_external_submissions_still_need_source_verification(self):
        block = "[[suggestion]] Please submit a revised proposal to the Community Fund DAO.\n[[basis:C1]]"
        info = {"warnings": []}
        self.assertEqual(check_sentences(block, info), block)
        self.assertFalse(info["warnings"])

    def test_uncertain_and_negated_advice_stays_visible_with_a_single_warning(self):
        block = ("The updated proposal lacks tests. 不建议重提。We do not recommend resubmitting. "
                 "We do not invite you to resubmit. 申请人重新提交的代码仍缺少测试。")
        info = {"warnings": []}
        self.assertEqual(check_sentences(block, info), block)
        self.assertEqual(len(info["warnings"]), 1)
