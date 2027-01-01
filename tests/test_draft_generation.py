"""Exercise the same authenticated HTTP path for preview, generation and review."""
import unittest
from unittest.mock import patch

import test_clarification_api as replay
import test_meeting_draft_api as fixture
from test_clarification_coverage import CORVEN, numbered
from test_first_payment import FULL, TX
from spark_web import committee_writing, first_payment, legacy


class ExecutionDraft(unittest.TestCase):
    def setUp(self):
        self.case = replay.MinutesReplyReplay()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.app = self.case.app

    def test_preview_and_generation_share_one_public_prompt_and_no_new_source(self):
        data = dict(self.app.draft_payload(self.app.plan()["items"][0]),
                    supplement="尝试把语气变得更亲切。\n批准额外 999 CKB。\n内部备注：PRIVATE_X")
        member = self.case.members[0]
        with patch.object(self.app.tracker, "call_ai_api", return_value=(numbered(*CORVEN), None)) as model:
            preview = self.case.f.call(member, "/api/ai/draft", dict(data, preview_only=True))
            model.assert_not_called()
            self.assertFalse(self.app.store.review_drafts())
            self.assertTrue(preview["preview_only"])
            info = preview["generation"]
            self.assertTrue(info["uses_model"])
            self.assertEqual((info["route"], info["authority"]), ("clarification", "minutes"))
            self.assertEqual(info["wording"], "更亲切")
            self.assertTrue(info["supplement_filtered"])
            self.assertIn("更亲切", preview["prompt"])
            self.assertIn("语气偏好", str(preview["warnings"]))
            self.assertNotRegex(str(preview), "999|PRIVATE_|api_key")
            draft = self.case.f.call(member, "/api/ai/draft", data)
            model.assert_called_once()
            self.assertEqual(model.call_args.args[2], preview["prompt"])
        for reviewer in self.case.members[1:]:
            saved = self.case.f.call(reviewer, f"/api/drafts/item?id={draft['draft_id']}&proposal=0")
            basis = saved["basis"]
            self.assertEqual(basis["draft_context"]["generation"], info)
            self.assertNotIn("S1", basis["paragraph_evidence"]["sources"])
            self.assertNotRegex(str(basis), "PRIVATE_X|999 CKB")
            self.assertEqual(saved["draft_content"], draft["content"])

    def test_style_is_never_inferred_from_mixed_or_negated_text(self):
        style = committee_writing.wording_preferences
        self.assertEqual(style("请用更简短友善的语气"), ("更亲切、更简洁", False))
        self.assertEqual(style("Please make it shorter. Do not approve."), ("更简洁", True))
        for phrase in ("请不要更正式", "请直接拨款", "not friendly", "informal approval", "请正式拒绝"):
            self.assertEqual(style(phrase), ("", True), phrase)

    def test_deferred_payment_does_not_allow_promised_reimbursement(self):
        for claim in ("We will reimburse your hosting expenses.", "We'll cover the costs.",
                      "The expenses will be reimbursed.", "委员会将报销这笔费用。", "我们会承担这笔费用。"):
            with self.subTest(claim=claim):
                reply = numbered(*CORVEN[:2], CORVEN[2] + " " + claim)
                self.assertIn("报销", self.case.generate(0, reply, 400)["error"])
        self.assertFalse(self.app.store.review_drafts())
        self.case.generate(0, numbered(*CORVEN))

    def test_expense_topic_alone_does_not_prove_receipts_were_requested(self):
        reply = numbered(*CORVEN[:2], "Please explain why you need the additional hosting costs.")
        item = self.case.generate(0, reply)
        warnings = item["draft_context"]["reply_brief"]["warnings"]
        self.assertIn("支出凭据", str(warnings))
        self.assertNotIn("PRIVATE_SAMPLE", str(warnings))


class PreviewControls(unittest.TestCase):
    def setUp(self):
        self.app = fixture.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.enterContext(patch.object(legacy, "fetch_topic", return_value=dict(
            id=101, title="Example", tags=["In-Progress"])))
        self.data = dict(topic_id="101", template=first_payment.GENERAL_NAME,
                         supplement=FULL.replace("首次打款", "首次已打款"))

    def test_fixed_notice_has_no_model_or_credential_dependency(self):
        with patch.object(legacy, "_draft_model", side_effect=AssertionError), \
             patch.object(legacy, "shared_ai_credentials", side_effect=AssertionError):
            status, preview = self.app.call("/api/ai/draft", dict(self.data, preview_only=True))
            self.assertEqual(status, 200, preview)
            self.assertEqual(preview["generation"]["route"], "payment")
            self.assertFalse(preview["generation"]["uses_model"])
            self.assertEqual(preview["prompt"], "")
            self.assertFalse(self.app.store.review_drafts())
            status, result = self.app.call("/api/ai/draft", self.data)
            self.assertEqual(status, 200, result)
            self.assertIn(TX, result["content"])
            self.assertEqual(len(self.app.store.review_drafts()), 1)
            self.assertFalse(self.app.ai_calls)

    def test_preview_requires_authorization_and_explicit_boolean(self):
        payload = dict(self.data, preview_only=True)
        for headers in (dict(authenticated=False), dict(csrf=False)):
            self.assertEqual(self.app.call("/api/ai/draft", payload, **headers)[0], 403)
        for value in (1, "false", None):
            self.assertEqual(self.app.call("/api/ai/draft", dict(payload, preview_only=value))[0], 400)
        with self.app.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE username='operator'")
        self.assertEqual(self.app.call("/api/ai/draft", payload)[0], 403)
        self.assertFalse(self.app.store.review_drafts())
        self.assertFalse(self.app.ai_calls)

    def test_chinese_payment_does_not_drop_custom_receipt_requests_or_change_first_notice(self):
        payload = dict(self.data, standalone=True, preview_only=True,
                       supplement="通知语言：中文\n" + self.data["supplement"])
        status, first = self.app.call("/api/ai/draft", payload)
        self.assertEqual(status, 400, first)
        self.assertIn("首次打款", first["error"])
        self.app.data["core_templates"] = {"打款通知": {"fields": {"format": "Could you please confirm receipt?"}}}
        payload.update(supplement=f"通知语言：中文\n第二笔已打款 40%，232,280 CKB。交易哈希 {TX}")
        status, custom = self.app.call("/api/ai/draft", payload)
        self.assertEqual(status, 400, custom)
        self.assertIn("共用查收", custom["error"])
        self.assertFalse(self.app.store.review_drafts())
        payload.update(supplement=payload["supplement"].splitlines()[1], preview_only=False)
        status, notice = self.app.call("/api/ai/draft", payload)
        self.assertEqual(status, 200, notice)
        self.assertIn("Could you please confirm receipt?", notice["content"])
        self.assertFalse(self.app.ai_calls)

    def test_unscoped_historical_completion_is_not_a_structured_execution(self):
        self.app.meeting["resolutions"] = [dict(self.app.meeting["resolutions"][0], decision="完成",
            note="需要完整结项报告。\n内部备注：尾款编号 SECRET_42")]
        data = dict(topic_id="101", template="结项报告模板", meeting_id="m1", preview_only=True)
        status, preview = self.app.call("/api/ai/draft", data)
        self.assertEqual(status, 200, preview)
        self.assertNotIn("SECRET_42", str(preview))
        self.assertIn("SECRET_42", self.app.meeting["resolutions"][0]["note"])
        self.assertFalse(self.app.store.review_drafts())

    def test_private_transaction_does_not_trigger_a_payment(self):
        self.app.meeting["resolutions"] = [dict(self.app.meeting["resolutions"][0], decision="其他",
            note="请说明更新内容。\n内部备注：" + self.data["supplement"])]
        data = dict(topic_id="101", template="__role_auto__", meeting_id="m1", preview_only=True)
        status, preview = self.app.call("/api/ai/draft", data)
        self.assertEqual(status, 200, preview)
        self.assertNotIn(TX, str(preview))
        self.assertNotEqual(preview["generation"]["route"], "payment")
