"""Exercise the complete plan → model prompt → public review queue boundary offline."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import test_meeting_draft_api as fixtures
from spark_web import legacy, meeting_drafts, review_basis, role_reply_templates


class PublicDraftTests(unittest.TestCase):
    def setUp(self):
        self.app = fixtures.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.enterContext(patch.object(legacy.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(legacy.project_tracking, "stage_history", return_value=[]))
        self.row = self.app.meeting["resolutions"][0]
        self.row.update(decision="拒绝", budget="", weekly_phase="pending", note="需求尚未验证。")
        self.payload = dict(topic_id="101", template=role_reply_templates.AUTO_TEMPLATE, meeting_id="m1")
        self.model = self.enterContext(patch.object(self.app.tracker, "call_ai_api",
            return_value=("Demand is still unproven.\n[[basis:N1]]", None)))

    def test_exclude_before_lookup_sources_prompt_cache_and_rewrite(self):
        self.model.return_value = ("Demand is still unproven.\n[[basis:N1,S1]]", None)
        for sep in ("\n内部备注：", "。内部意见：", "；**内部备注**：", " — Internal only: ",
                    "\n### Private notes\n", "【不对外公开】", " 仅供内部 ", " [Do not publish] "):
            with self.subTest(sep=sep):
                payload = dict(self.payload, supplement="公开信息" + sep + "DEMO_PRIVATE_441\n\nTAIL_510")
                with patch.object(legacy.draft_templates, "select_knowledge", return_value=[]) as lookup:
                    status, result = self.app.call("/api/ai/draft", payload)
                self.assertEqual(status, 200, result)
                self.assertIn("公开信息", lookup.call_args.args[4])
                self.assertNotRegex(lookup.call_args.args[4], "DEMO_PRIVATE|TAIL_510")
                self.assertIn("公开信息", result["prompt"])
                self.assertNotRegex(json.dumps(result, ensure_ascii=False), "DEMO_PRIVATE|TAIL_510")
                self.assertTrue(any("人工补充" in w for w in result["draft_context"]["writing"]["warnings"]))
                sources = result["draft_basis"]["paragraph_evidence"]["sources"]
                self.assertIn("公开信息", sources["S1"]["text"])
        self.assertNotRegex(str(self.app.store.review_drafts()), "DEMO_PRIVATE|TAIL_510")

    def test_unguarded_output_is_not_saved_or_echoed_in_errors(self):
        payload = dict(self.payload, supplement="公开事实\n内部备注：SENTINEL_492\n\n仅此结果不得外发")
        for leak in ("Sentinel_492", "仅此结果不得外发", "Internal only: invented.", "内部备注：会议细节"):
            with self.subTest(leak=leak):
                self.model.return_value = ("Demand is unproven.\n[[basis:N1]]\n\n" + leak, None)
                status, error = self.app.call("/api/ai/draft", payload)
                self.assertEqual(status, 400, error)
                self.assertNotIn(leak, str(error))
        self.assertEqual(self.app.store.review_drafts(), [])

    def test_nonformal_opinions_and_legacy_sources_are_filtered(self):
        snapshot = dict(week="2026-12-09", decision="", votes={}, conflict=False, confirmed_majority=False,
                        items=[dict(username="hanssen", decision="", note="演示\n内部备注：HIDDEN_712")])
        raw = deepcopy(snapshot)
        payload = dict(topic_id="101", template="Pending (打回待完善)", supplement="请补充演示\n内部备注：HIDDEN_888")
        plan = legacy.ai_draft_plan(payload, forum_username="hanssen", committee_opinions=snapshot)
        sources = review_basis.generation_sources(plan)
        self.assertNotIn("HIDDEN_", str(plan["stages"]) + str(sources))
        self.assertIn("演示", sources["C1"]["text"])
        self.assertEqual(snapshot, raw)
        self.assertEqual(plan["draft_basis"]["committee_opinions"], raw)
        historical = {"draft_basis": {"committee_opinions": raw,
                      "draft_context": {"materials": {"supplement": payload["supplement"]}}}}
        self.assertNotIn("HIDDEN_", str(review_basis.generation_sources(dict(historical, is_pre_review=False))))

    def test_recorded_permission_reaches_prompt_and_final_output_for_two_signers(self):
        for name in ("xingtianchunyan", "hanssen"):
            for fields, expected in [
                ({"note": "不建议重提。"}, False), ({"note": "是否允许重提？"}, False),
                ({"note": "We do not encourage you to resubmit."}, False),
                ({"note": "可以重提。"}, True),
                ({"note": "可以重提。", "resubmission": "unspecified"}, False),
                ({"note": "可以重提。", "resubmission": "deny"}, False),
                ({"note": "不建议重提。", "resubmission": "allow"}, False),
                ({"note": "需求尚未验证。", "resubmission": "allow"}, True),
            ]:
                with self.subTest(name=name, fields=fields):
                    self.row.pop("resubmission", None)
                    self.row.update(fields)
                    plan = legacy.ai_draft_plan(dict(self.payload, resubmission="allow"), forum_username=name)
                    self.assertEqual(plan["writing"]["invitation"], expected)
                    self.assertTrue(plan["writing"]["invitation_source"])
                    self.assertEqual("本次已明确允许重提" in str(plan["stages"]), expected)
                    body = "Demand is unproven.\n[[basis:N1]]\n\nYou may resubmit your proposal."
                    content = review_basis.finish_draft(plan, body, review_basis.generation_sources(plan))
                    self.assertEqual("may resubmit" in content, expected)
                    self.assertIn("Demand is unproven", content)

    def test_consent_change_invalidates_selected_resolution(self):
        key = meeting_drafts.resolution_fingerprint("m1", 0, self.row)
        self.row["resubmission"] = "deny"
        with self.assertRaisesRegex(ValueError, "指纹"):
            legacy.ai_draft_plan(dict(self.payload, resolution_index=0, resolution_fingerprint=key))
        self.model.assert_not_called()

    def test_new_meeting_never_infers_permission_from_prose(self):
        original = dict(self.row, note="欢迎重提。")
        with patch.object(legacy, "save_data"):
            result = legacy.new_meeting(dict(resolutions=[original]))
        self.assertEqual(result["resolutions"][0].get("resubmission"), "unspecified")

    def test_old_editor_keeps_denial_and_never_transfers_it_to_another_round(self):
        self.row.update(resubmission="deny", note="欢迎重提")
        old_style = {k: v for k, v in self.row.items() if k != "resubmission"}
        other = dict(old_style, round="R2")
        history = dict(old_style, round="R3")
        self.app.meeting["resolutions"].append(deepcopy(history))
        with patch.object(legacy, "save_data"):
            result = legacy.update_meeting("m1", dict(resolutions=[other, old_style, history]))
        saved = result["resolutions"]
        self.assertEqual(saved[1].get("resubmission"), "deny")
        self.assertEqual(saved[0].get("resubmission"), "unspecified")
        self.assertNotIn("resubmission", saved[2])

    def test_rewrite_cannot_put_an_invitation_back_into_a_rejection(self):
        import test_proposal_prose as examples
        from spark_web.comment_rewrite import validate_replacement
        doc = examples.doc()
        note = dict(quote=examples.REASON, start_offset=len(examples.FIXED)+2,
                    end_offset=len(doc["draft_content"]))
        phrase = "Adoption remains unclear. You may resubmit the proposal."
        for choice in ("unspecified", "deny", "allow"):
            doc["basis"]["resolution"]["resubmission"] = choice
            if choice == "allow":
                self.assertEqual(validate_replacement(doc, note, phrase, ai=True), phrase)
            else:
                with self.assertRaisesRegex(ValueError, "重提"):
                    validate_replacement(doc, note, phrase, ai=True)
        with self.assertRaisesRegex(ValueError, "内部"):
            validate_replacement(doc, note, "Adoption is unclear. 内部备注：保留细节", ai=True)

    def test_unlinked_historical_votes_cannot_bypass_recorded_denial(self):
        week = "2026-12-09"
        self.app.meeting.update(date=week)
        self.row.update(resubmission="deny", note="需求尚未验证")
        for member in ("hanssen", "zz_tovarishch"):
            self.app.store.save_meeting_opinion("101", week, member, "拒绝 · 可重提", "需求不足。")
        payload = dict(topic_id="101", opinion_week=week, knowledge_mode="off", template=role_reply_templates.AUTO_TEMPLATE)
        with patch.object(legacy, "fetch_topic", return_value=self.app.pre_review_fixture()):
            status, result = self.app.call("/api/ai/draft", payload)
        self.assertEqual(status, 400, result)
        self.assertIn("纪要", result["error"])
        self.model.assert_not_called()
