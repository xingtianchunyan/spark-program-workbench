"""Approval wording must not change the underlying decision, amount or voting rules."""
import unittest

from spark_web import approval_notice, legacy, meeting_agenda, meeting_drafts as drafts, role_reply_templates


PLAIN = drafts.APPLICATION_TEMPLATES["approved"]
CONDITIONAL = drafts.APPLICATION_TEMPLATES["conditional"]
AUTO = role_reply_templates.AUTO_TEMPLATE
TEMPLATES = {key: {"template": key} for key in (
    *drafts.APPLICATION_TEMPLATES.values(), *drafts.DECISION_TEMPLATES.values(),
    *drafts.SCENE_TEMPLATES.values(), drafts.SIMPLE_TEMPLATE)}
WEEK = "2026-12-09"


def votes(first, second="", minority="", liaison=""):
    return meeting_agenda.opinion_snapshot(WEEK, [
        dict(username="zz_tovarishch", decision="通过", note=first),
        dict(username="hanssen", decision="通过", note=second),
        dict(username="yixiu.ckbfans.bit", decision="待定", note=minority),
        dict(username="xingtianchunyan", decision="通过", note=liaison),
    ])


def resolve(*, tags=(), requested=AUTO, **kwargs):
    topic = {"tags": list(tags)}
    return drafts.resolve_draft_inputs(TEMPLATES, topic, drafts.reply_history(topic, set()),
                                       initial_review=not tags, requested=requested, **kwargs)


class ApprovalRoutingTests(unittest.TestCase):
    def test_integration_scope_can_describe_wallets_and_api_calls(self):
        scope = "Test the wallet integration and document the RPC calls."
        approval = dict(confirmed=True, language="en", conditional=True, scope=scope)
        self.assertEqual(approval_notice._scope(approval, ""), scope)
        for invalid in ("Schedule a weekly call.", "Share your CKB wallet address.", "Arrange a video meeting."):
            with self.assertRaises(ValueError):
                approval_notice._scope(dict(approval, scope=invalid), "")

    def test_narrower_offer_in_single_batch_and_preexisting_plain_template(self):
        snapshot = votes("建议 $750，原申请 $1200。首期只做基础测试。"
                         "交运行记录，删去扩展目录和仪表板。")
        planned = drafts.plan_opinion_drafts(
            WEEK, {"101": snapshot}, templates=TEMPLATES, topic_loader=lambda _: {"tags": []},
            draft_guard=lambda *_: dict(selected=True, requires_confirmation=False, warnings=[]))["items"][0]
        self.assertEqual(planned["template"], CONDITIONAL)
        self.assertEqual(planned["decision"], "通过")
        self.assertEqual(snapshot["votes"], {"通过": 2, "待定": 1})
        for requested in (AUTO, planned["template"], PLAIN):
            item = resolve(opinions=snapshot, requested=requested)
            self.assertEqual(item["template"], CONDITIONAL)
            self.assertEqual(item["draft_situation"]["conclusion"]["id"], "approved")
            self.assertEqual(item["formal_decision"], "通过")

    def test_dissent_liaison_and_private_notes_never_determine_terms(self):
        snapshot = votes("支持。\n仅供内部：建议调整预算。", minority="有条件通过，需先提供演示。",
                         liaison="有条件通过，缩减范围。")
        item = resolve(opinions=snapshot)
        self.assertEqual(item["template"], PLAIN)
        self.assertNotIn("调整预算", str(item["draft_situation"]["matched_clauses"]))
        self.assertEqual(resolve(opinions=snapshot, requested=CONDITIONAL)["template"], CONDITIONAL)
        self.assertEqual(resolve(opinions=snapshot, supplement="本次仅保留基础版。")["template"], CONDITIONAL)
        record = {"decision": "通过", "note": "方案可行。\n仅供内部：尾款是否有条件通过？"}
        self.assertEqual(resolve(resolution=record)["template"], PLAIN)

    def test_explicit_unconditional_or_formal_decision_overrides_earlier_suggestions(self):
        for text in ("无条件通过。", "没有附加条件。", "Unconditionally approved."):
            result = resolve(resolution={"decision": "通过", "note": text},
                             opinions=votes("需先提供演示。"), requested=CONDITIONAL)
            self.assertEqual(result["template"], PLAIN)
        self.assertEqual(resolve(opinions=votes("无条件通过。之前曾建议缩减范围。"))["template"], PLAIN)
        self.assertEqual(resolve(opinions=votes("删去插件功能。"),
                                 resolution={"decision": "通过", "note": "按原方案执行。"})["template"], PLAIN)
        self.assertEqual(resolve(opinions=votes("无需调整预算。"))["template"], PLAIN)

    def test_offer_adjustment_and_explicit_conditional_resolution(self):
        for item in ({"decision": "有条件通过", "note": "外部项目中复现。"},
                     {"decision": "通过", "note": "原申请 $900，批准 $400。"},
                     {"decision": "通过", "budget": "$400", "note": "原预算 $900。"}):
            row = resolve(resolution=item)
            self.assertEqual(row["template"], CONDITIONAL)
            self.assertEqual(row["draft_situation"]["conclusion"]["id"], "approved")
        self.assertEqual(resolve(opinions=votes("建议 $500，原申请 $900。"))["template"], CONDITIONAL)
        self.assertEqual(resolve(opinions=votes("原申请 $900，建议 $900.00。"))["template"], PLAIN)
        self.assertEqual(resolve(tags=["Pending"], requested=CONDITIONAL, outcome="approved")["template"],
                         CONDITIONAL)

    def test_conditional_choice_does_not_replace_majority_or_change_decision(self):
        rejected = meeting_agenda.opinion_snapshot(WEEK, [
            dict(username=user, decision="拒绝", note="暂不支持。") for user in ("hanssen", "zz_tovarishch")])
        with self.assertRaises(drafts.DraftNeedsConfirmation):
            resolve(opinions=rejected, requested=CONDITIONAL)
        single = meeting_agenda.opinion_snapshot(WEEK, [
            dict(username="hanssen", decision="通过", note="有条件通过。")])
        with self.assertRaises(drafts.CommitteeReviewConfirmation):
            resolve(opinions=single, requested=CONDITIONAL)
        with self.assertRaises(drafts.DraftNeedsConfirmation):
            resolve(resolution={"decision": "待定"}, requested=CONDITIONAL)

    def test_stage_and_subject_protect_execution_actions(self):
        for note, matter in (("M2 验收有条件通过。", "milestone"),
                             ("有条件通过尾款拨款。", "funding"), ("预算调整为 $400。", "change")):
            decision = {"decision": "通过", "note": note}
            self.assertEqual(resolve(tags=["In-Progress"], resolution=decision)["template"],
                             drafts.SCENE_TEMPLATES[matter])
            with self.assertRaises(drafts.DraftNeedsConfirmation):
                resolve(tags=["In-Progress"], resolution=decision, requested=CONDITIONAL)
            if matter != "change":
                self.assertNotIn(resolve(opinions=votes(note))["template"], drafts.APPROVAL_TEMPLATES)

    def test_future_payout_and_reporting_terms_belong_to_the_initial_grant(self):
        cases = (("立项通过，按里程碑拨款。", PLAIN),
                 ("有条件通过，核准 $400，按里程碑拨款。", CONDITIONAL),
                 ("立项通过，需提交周报。", PLAIN),
                 ("立项通过。资金分阶段发放，需每周提交周报。", PLAIN),
                 ("有条件通过，预算调整为 $400，分批发放。", CONDITIONAL))
        for tags in ([], ["Submitted"], ["Pending"]):
            for note, expected in cases:
                with self.subTest(tags=tags, note=note):
                    row = resolve(tags=tags, resolution={"decision": "通过", "note": note, "budget": "$400"})
                    self.assertEqual(row["template"], expected)
                    self.assertEqual(row["draft_situation"]["request"]["ids"], ["application"])
                    self.assertEqual(row["draft_situation"]["conclusion"]["id"], "approved")
                    self.assertEqual(resolve(tags=tags, opinions=votes(note))["template"], expected)
        row = resolve(tags=["Pending"], resolution={"decision": "有条件通过", "note": "按里程碑拨款。"})
        self.assertEqual(row["template"], CONDITIONAL)

    def test_terms_do_not_hide_execution_requests_or_actual_payments(self):
        for note, subject in (("立项通过，按里程碑拨款，另有拨款申请。", "funding"),
                              ("立项通过，按里程碑拨款申请。", "funding"),
                              ("立项通过，按里程碑拨款。首款已打款。", "payment"),
                              ("立项通过，需提交周报。催促补交上周周报。", "progress"),
                              ("立项通过，分批发放。另需复核 M1 验收。", "milestone")):
            with self.subTest(note=note):
                row = resolve(tags=["Pending"], resolution={"decision": "通过", "note": note})
                self.assertEqual(row["draft_situation"]["request"]["ids"], ["application", subject])
                self.assertEqual(row["draft_situation"]["conclusion"]["id"], "itemized")
                self.assertNotIn(row["template"], drafts.APPROVAL_TEMPLATES)
        for tags, note in ((["In-Progress"], "有条件通过，按里程碑拨款。"),
                           (["Pending"], "按里程碑拨款。"), (["Pending"], "此前立项通过。按里程碑拨款。")):
            row = resolve(tags=tags, resolution={"decision": "通过", "note": note})
            self.assertEqual(row["draft_situation"]["request"]["ids"], ["funding"])

    def test_meeting_preview_and_single_treat_revised_budget_as_application_term(self):
        for note in ("立项通过，预算调整为 $400。", "有条件，删去附加功能。", "Approval subject to revised scope."):
            row = {"project": "Proposal", "decision": "通过", "note": note, "budget": "$400",
                   "main_post_url": "https://talk.nervos.org/t/101"}
            preview = drafts.plan_meeting_drafts(
                {"id": "1", "resolutions": [row]}, templates=TEMPLATES, post_matcher=lambda _: "",
                topic_loader=lambda _: {"tags": ["Pending"]}, requested_template=AUTO)["items"][0]
            self.assertEqual(preview["template"], CONDITIONAL)
            self.assertEqual(preview["draft_situation"]["request"]["ids"], ["application"])
            for requested in (AUTO, PLAIN, CONDITIONAL):
                self.assertEqual(resolve(tags=["Pending"], resolution=row, requested=requested)["template"],
                                 CONDITIONAL)


class MeetingInputTests(unittest.TestCase):
    def test_decision_qualifier_survives_numbered_and_table_import(self):
        for text in ("1. Alpha：有条件通过 $400。", "Alpha | 有条件通过 | $400 | 仅保留基础版",
                     "项目：Alpha | 决议：有条件通过 | 预算：$400 | 备注：仅保留基础版"):
            row = legacy.parse_meeting_text(text)["resolutions"][0]
            self.assertEqual((row["decision"], row["budget"]), ("通过", "$400"))
            self.assertIn("有条件通过", row["note"])
            self.assertEqual(resolve(resolution=row)["template"], CONDITIONAL)

    def test_only_confirmed_total_is_selected_and_original_amounts_are_preserved(self):
        example = "有条件通过，原申请 $900，建议 $500，核准 $400，首期 $100，尾款 $300。"
        row = legacy.parse_meeting_numbered_format("1. Alpha：" + example)[0]
        self.assertEqual(row["note"], example)
        self.assertEqual(row["budget"], "$400")
        for text, expected in (("通过，原申请 $900，批 $400", "$400"),
                               ("通过，总预算 1,200 USD，首期 400 USD", "1,200 USD"),
                               ("通过，首期 $100，尾款 $300", ""), ("通过，首期 $400", ""),
                               ("通过，原申请 $900", ""), ("通过，建议 $500", ""),
                               ("通过，预算下调 $400", ""), ("通过，批 $400 或 $500", ""),
                               ("通过，核准 $400，核准 $500", ""), ("通过。\n仅供内部：建议批 $500。", "")):
            with self.subTest(text=text):
                self.assertEqual(legacy.parse_meeting_numbered_format("1. Alpha：" + text)[0]["budget"], expected)
