"""Offline HTTP coverage of new single-topic drafts and existing committee entry points."""
import json
import unittest
from unittest.mock import patch

import test_first_payment as payment
import test_meeting_draft_api as fixtures
from spark_web import first_payment, legacy, notice_scope, role_reply_templates, server


WEEK = "2026-11-25"
DRAFT = "/api/ai/draft"
CHOICES = "/api/ai/drafts/choices"
AUTO = role_reply_templates.AUTO_TEMPLATE


class StandaloneDraftAPI(unittest.TestCase):
    def setUp(self):
        self.app = fixtures.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.store = self.app.store
        self.enterContext(patch.object(server, "utcnow", return_value=WEEK+"T04:00:00Z"))
        self.enterContext(patch.object(legacy, "load_cache", return_value={}))
        self.enterContext(patch.object(legacy.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(legacy.project_tracking, "stage_history", return_value=[]))

    @staticmethod
    def single(**fields):
        return dict(dict(topic_id="101", template=AUTO, meeting_id="", standalone=True,
                         manual_destination=True, knowledge_mode="off"), **fields)

    def generate(self, **fields):
        code, result = self.app.call(DRAFT, self.single(**fields))
        self.assertEqual(code, 200, result)
        doc = self.store.review_document(result["draft_id"])
        self.assertEqual((doc["reply_week"], doc["draft_content"]), (WEEK, result["content"]))
        self.assertEqual(doc["basis"], result["draft_basis"])
        self.assertIs(doc["basis"].get("standalone"), True)
        self.assertTrue(notice_scope.standalone(doc["basis"]))
        self.assertFalse({"meeting_id", "resolution", "committee_opinions", "notice_format"} & doc["basis"].keys())
        self.assertFalse({"approval", "settlement_receipt", "fixed_decision", "committee_opinions"}
                         & result["draft_context"].keys())
        return result

    def test_unlinked_templates_create_separate_reviewable_drafts_without_minutes(self):
        self.app.data["meetings"] = []
        legacy.fetch_topic.side_effect = lambda topic: dict(id=int(topic), title="Project", tags=["In-Progress"])
        self.assertEqual(self.app.call(CHOICES, self.single()), (200, dict(week=WEEK, drafts=[])))
        templates = (AUTO, "进展 · 日常回应", "关闭 · 简短通知", "关停通知",
                     "结项 · 确认完成", "结项 · 部分验收", "结项报告模板")
        ids = set()
        for template in templates:
            with self.subTest(template=template):
                result = self.generate(template=template, supplement="请补充复现步骤。\n内部备注：HIDDEN_0735")
                ctx = result["draft_context"]
                self.assertIn("请补充复现步骤", result["prompt"])
                self.assertNotIn("HIDDEN_0735", str(result))
                self.assertNotIn("HIDDEN_0735", self.app.ai_calls[-1])
                self.assertEqual(ctx["kind"], "report" if template in ("关停通知", "结项报告模板") else "reply")
                if template != AUTO:
                    self.assertEqual(ctx["selected_template"], template)
                ids.add(result["draft_id"])
        self.assertEqual(len(ids), len(templates))
        self.assertEqual({d["id"] for d in self.store.review_drafts("pending")}, ids)

    def test_same_week_votes_and_approved_minutes_are_used_only_by_the_committee_entry(self):
        for member in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("101", WEEK, member, "通过", "VOTE_ONLY_332")
        result = self.generate()
        self.assertNotRegex(str(result), "VOTE_ONLY_332|ALPHA_ONLY_REASON")
        self.assertNotRegex(self.app.ai_calls[-1], "VOTE_ONLY_332|ALPHA_ONLY_REASON")
        code, preview = self.app.call(DRAFT, dict(topic_id="101", template=AUTO, meeting_id="",
                                                 opinion_week=WEEK, approval_preview=True))
        self.assertEqual(code, 409, preview)
        terms = preview["approval_confirmation"]
        self.assertEqual(terms["amount"], "500")
        self.assertIn("ALPHA_ONLY_REASON", str(terms))
        self.assertIn("VOTE_ONLY_332", str(terms))
        self.assertEqual(len(self.store.review_drafts()), 1)

    def test_candidate_without_tags_can_receive_a_message_before_or_after_formal_votes(self):
        self.app.data["meetings"] = []
        self.store.set_meta("agenda_candidate:"+WEEK+":101", json.dumps(dict(topic_id="101", title="Alpha")))
        legacy.fetch_topic.side_effect = lambda topic: dict(id=int(topic), title="Alpha", tags=[])
        self.assertIn("101", server._pre_topics(WEEK))
        self.generate()
        card = dict(topic_id="101", template=AUTO, meeting_id="", opinion_week=WEEK, knowledge_mode="off")
        code, error = self.app.call(DRAFT, card)
        self.assertEqual(code, 400, error)
        self.assertIn("立项评审", error["error"])
        for member in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("101", WEEK, member, "拒绝", "VOTE_ONLY_504")
        self.assertNotIn("VOTE_ONLY_504", str(self.generate()))
        code, reply = self.app.call(DRAFT, card)
        self.assertEqual(code, 200, reply)
        self.assertNotIn("standalone", reply["draft_basis"])
        self.assertTrue(reply["draft_context"]["committee_opinions"]["formal_review"])
        self.assertEqual(reply["draft_context"]["selected_template"], "立项 · 拒绝")

    def test_explicit_meeting_still_supplies_the_selected_topic_decision(self):
        self.app.meeting["resolutions"][1]["note"] = "请补充复现步骤。"
        code, result = self.app.call(DRAFT, dict(topic_id="202", template=AUTO, meeting_id="m1",
                                                manual_destination=True, knowledge_mode="off"))
        self.assertEqual(code, 200, result)
        basis = result["draft_basis"]
        self.assertNotIn("standalone", basis)
        self.assertEqual((basis["meeting_id"], basis["resolution_index"]), ("m1", 1))
        self.assertEqual(basis["resolution"]["decision"], "待定")
        self.assertIn("请补充复现步骤", result["prompt"])

    def test_standalone_rejects_mixed_sources_before_model_or_storage(self):
        for extra in (dict(meeting_id="m1"), dict(resolution_index=0), dict(opinion_fingerprint="votes"),
                      dict(opinion_week=WEEK), dict(minutes_selection=[]), dict(notice_format="short"),
                      dict(standalone="true")):
            for endpoint in (CHOICES, DRAFT):
                with self.subTest(endpoint=endpoint, fields=extra):
                    code, result = self.app.call(endpoint, self.single(**extra))
                    self.assertEqual(code, 400, result)
        self.assertFalse(self.app.ai_calls)
        self.assertFalse(self.store.review_drafts())

    def test_explicit_approval_still_confirms_terms_without_a_meeting(self):
        self.app.data["meetings"] = []
        payload = self.single(template="立项 · 通过", draft_matter="application", draft_outcome="approved",
                              supplement="委员会通过立项。", approval_preview=True)
        code, preview = self.app.call(DRAFT, payload)
        self.assertEqual(code, 409, preview)
        terms = preview["approval_confirmation"]
        self.assertFalse(terms["amount_locked"])
        self.assertFalse(self.store.review_drafts())
        code, result = self.app.call(DRAFT, dict(payload, approval_terms=dict(terms, amount="500")))
        self.assertEqual(code, 200, result)
        self.assertNotIn("meeting_id", result["draft_basis"])
        self.assertNotIn("standalone", result["draft_basis"])
        self.assertEqual(result["draft_context"]["approval"]["amount"], "500")

    def test_first_payment_requires_evidence_and_keeps_its_own_scope(self):
        self.app.data["meetings"] = []
        legacy.fetch_topic.side_effect = lambda topic: dict(id=int(topic), title="Project", tags=["In-Progress"])
        payload = self.single(template=first_payment.NAME)
        full = payment.FULL.replace("首次打款", "首次已打款")
        for incomplete in ("", full.replace(payment.LINK, "")):
            with self.subTest(incomplete=incomplete):
                code, error = self.app.call(DRAFT, dict(payload, supplement=incomplete))
                self.assertEqual(code, 400, error)
        code, preview = self.app.call(DRAFT, dict(payload, supplement=full.replace(payment.WALLET, "")))
        self.assertEqual(code, 409, preview)
        self.assertEqual(preview["first_payment_confirmation"]["wallet"], "")
        self.assertFalse(self.store.review_drafts())
        code, result = self.app.call(DRAFT, dict(payload, supplement=full))
        self.assertEqual(code, 200, result)
        self.assertNotIn("standalone", result["draft_basis"])
        self.assertEqual(notice_scope.first_notice(result["draft_basis"], result["content"]),
                         dict(amount="76923", percent="20", currency="CKB"))
        self.assertIn(payment.TX, result["content"])
        self.assertFalse(self.app.ai_calls)
