import unittest
from types import SimpleNamespace

from spark_web import draft_templates as drafts, legacy, role_reply_templates


def post(number, username, text, **extra):
    return {"id": number * 100, "post_number": number, "username": username, "cooked": text, **extra}


def topic(*replies, **extra):
    return {"post_stream": {"posts": [post(1, "alice", "Proposal"), *replies]}, **extra}


class OpeningTests(unittest.TestCase):
    def get_history(self, value):
        return drafts.reply_history(value, {"hanssen", "xingtianchunyan"})

    def test_first_pending_ignores_other_members_and_system_posts(self):
        history = self.get_history(topic(post(2, "random", "Please revise"),
                                         post(3, "Hanssen", "A status change", post_type=3)))
        opening = drafts.opening_text(drafts.defaults("Pending (打回待完善)"), history, "alice")
        self.assertEqual(history["committee_replies"], 0)
        body = "Hi @alice, Thank you for revising the proposal.\n\nThe committee has moved it to Pending."
        self.assertEqual(drafts.format_reply(body, opening),
                         "Hi @alice,\n\nThank you for submitting your proposal.\n\n"
                         "The committee has moved it to Pending.")

    def test_follow_up_rejection_acknowledges_reply_without_claiming_revision(self):
        history = self.get_history(topic(post(3, "alice", "I disagree."), post(2, "Hanssen", "Please clarify.")))
        self.assertEqual(history["committee_posts"], [2])
        self.assertEqual(history["applicant_reply"], 3)
        opening = drafts.opening_text(drafts.defaults("Rejection (拒绝通知)"), history, "alice")
        body = "Thank you for submitting your proposal.\n\nThe committee declines the application."
        self.assertIn("Thank you for your reply.", drafts.format_reply(body, opening))
        self.assertNotIn("submitting", drafts.format_reply(body, opening))

    def test_follow_up_with_no_new_reply_and_pre_review_history(self):
        history = self.get_history(topic(post(2, "xingtianchunyan", "Personal pre-review feedback.")))
        self.assertEqual(history["committee_replies"], 0)
        self.assertEqual(history["liaison_posts"], [2])
        self.assertEqual(history["opening_key"], "follow_up")
        history = self.get_history(topic(post(2, "Hanssen", "Pending"), post(3, "random", "Looks good")))
        self.assertEqual(history["committee_replies"], 1)
        self.assertEqual(history["opening_key"], "follow_up")

    def test_partial_history_never_claims_this_is_the_first_reply(self):
        value = topic(posts_count=7)
        self.assertEqual(self.get_history(value)["opening_key"], "neutral")
        value = topic(_fetch_incomplete=True)
        self.assertEqual(self.get_history(value)["opening_key"], "neutral")
        value = topic()
        value["post_stream"]["stream"] = [100, 200]
        self.assertEqual(self.get_history(value)["opening_key"], "neutral")

    def test_tracking_counts_one_floor_once_even_when_two_stages_exist(self):
        history = self.get_history(topic(post(3, "alice", "New evidence."), post(2, "Hanssen", "Please clarify.")))
        result = drafts.check_opening_history(history, [
            {"status": "Submitted", "post_number": 1},
            {"status": "Pending", "post_number": 2},
            {"status": "Rejection", "post_number": 2},
        ])
        self.assertEqual(result["committee_replies"], 1)
        self.assertEqual(result["opening_key"], "reply")
        self.assertEqual(result["tracking_check"]["matched"],
                         [{"post_number": 2, "statuses": ["Pending", "Rejection"]}])

    def test_tracking_disagreement_or_classification_alone_cannot_prove_first_reply(self):
        history = self.get_history(topic())
        tracking = [{"status": "Pending", "post_number": None, "summary": "当前 Talk 分类标签"}]
        tag_only = drafts.check_opening_history(history, tracking)
        self.assertEqual(tag_only["committee_replies"], 0)
        self.assertEqual(tag_only["opening_key"], "neutral")
        self.assertTrue(tag_only["tracking_check"]["tag_only"])
        pending = {"status": "Pending", "post_number": 12}
        mismatch = drafts.check_opening_history(history, tracking + [pending, pending])
        self.assertEqual(mismatch["tracking_check"]["unconfirmed"], [12])
        self.assertEqual(mismatch["opening_key"], "neutral")
        self.assertEqual(history["opening_key"], "first")

    def test_reports_and_manual_opening_can_preserve_full_body(self):
        history = self.get_history(topic())
        report = drafts.defaults("结项报告模板")
        self.assertEqual(drafts.opening_text(report, history, "alice"), "")
        self.assertEqual(drafts.opening_text({**report, "kind": "reply", "opening": "off"}, history, "alice"), "")

    def test_ending_distinguishes_liaison_from_prior_committee_replies(self):
        structure = drafts.defaults("Pending (打回待完善)")
        cases = [
            (topic(post(2, "hanssen", "Personal pre-review feedback.")), "first"),
            (topic(post(2, "hanssen", "Please clarify.")), "follow_up"),
            (topic(post(2, "hanssen", "Please clarify."), post(3, "alice", "Here are the details.")), "reply"),
            (topic(posts_count=2), "neutral"),
        ]
        for value, key in cases:
            history = self.get_history(value)
            self.assertEqual(drafts.reply_ending(structure, history), (key, drafts.ENDINGS["en"][key]))
        self.assertEqual(drafts.reply_ending(drafts.defaults("结项报告模板"), self.get_history(topic())),
                         ("", ""))

    def test_suffix_replacement_preserves_action_and_separates_signature(self):
        body = "Pending.\n\nPlease add a demo link. Looking forward to the updated version!\n\nBest,\nOld signer"
        self.assertEqual(drafts.format_reply(body, "", "We appreciate your time.", "New signer"),
                         "Pending.\n\nPlease add a demo link.\n\nWe appreciate your time.\n\nNew signer")

    def test_greeting_only_keeps_specific_progress_acknowledgment(self):
        opening = drafts.opening_text(drafts.defaults("周报互动-鼓励"), self.get_history(topic()), "alice",
                                      greeting_only=True)
        body = "Hi @alice,\n\nThank you for the update on wallet onboarding."
        self.assertEqual(drafts.format_reply(body, opening), body)


class EffectiveTemplateTests(unittest.TestCase):
    def test_application_guide_only_uses_public_body_fields(self):
        sections = {
            "decision": "UNRELATED_DECISION",
            "format": "Dear [applicant],\nOLD_FULL_LETTER",
            "reasons": "先回应本轮修订。\n内部备注：DO_NOT_SEND",
            "closing": "cc @old",
        }
        for pending in (True, False):
            default = drafts.PROPOSAL_PENDING_BODY if pending else drafts.PROPOSAL_REJECTION_BODY
            for invitation in ("Please resubmit your proposal.", "欢迎再次申请", "cc @old"):
                sections["next_steps"] = invitation
                guide = drafts.application_body_guide({"sections": sections}, pending=pending)
                self.assertEqual(guide, default + "\n先回应本轮修订。")
                self.assertEqual(sections["next_steps"], invitation)
            sections.update(reasons=default, next_steps="保留建议的前提。")
            self.assertEqual(drafts.application_body_guide({"sections": sections}, pending=pending),
                             default + "\n保留建议的前提。")
            sections["reasons"] = "先回应本轮修订。\n内部备注：DO_NOT_SEND"

    def test_each_role_template_keeps_its_example_in_effective_format(self):
        for name, template in role_reply_templates.library().items():
            with self.subTest(template=name):
                reference, _ = drafts.body_reference(template["structure"], template["template"])
                self.assertIn(template["source_text"], reference)
                self.assertIn("前提不成立时省去对应句", reference)

    def test_prompt_uses_format_and_rules_without_reintroducing_raw_example(self):
        structure = drafts.defaults("Approved (通过通知)", builtin=True)
        structure["sections"]["format"] = "Opening sentence: The grant covers [confirmed scope]."
        prompt = legacy._standard_prompt("Approved (通过通知)", "原模板示例默认为 20%", {"title": "Alpha"},
                                         structure=structure)
        self.assertIn("The grant covers [confirmed scope]", prompt)
        self.assertIn("Proposal Content Lock", prompt)
        self.assertIn("省略未约定整项", prompt)
        self.assertNotIn("原模板示例默认为 20%", prompt)

    def test_closure_and_completion_require_case_evidence_for_optional_sections(self):
        for template, required in (("关停通知", ("追款", "未明确时整项省略")),
                                   ("结项报告模板", ("Spark Committee Insights", "顶格或首次类型"))):
            prompt = legacy._standard_prompt(template, "历史项目已拨款不再追回", {"title": "Alpha"},
                                             structure=drafts.defaults(template, builtin=True))
            for value in required:
                self.assertIn(value, prompt)
            self.assertNotIn("历史项目已拨款不再追回", prompt)


class KnowledgeSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tracker = SimpleNamespace(load_knowledge_chunks=lambda: [
            {"heading": "Fiber Network", "file": "ckb/asset-protocols.md", "content": "Fiber channels and liquidity"},
            {"heading": "Spore 与 DOB", "file": "ckb/asset-protocols.md", "content": "Spore and DOB"},
            {"heading": "Fiber case", "file": "spark/precedents.md", "content": "Fiber precedent"},
        ])

    def test_decision_template_does_not_force_tech_or_load_by_generic_keywords(self):
        self.assertEqual(drafts.select_knowledge(self.tracker, "auto", "reply",
                                                 {"title": "CKB Fiber"}, "同意中期 40%，补视频"), [])
        self.assertEqual(drafts.select_knowledge(self.tracker, "topic", "reply",
                                                 {"title": "CKB 钱包"}, ""), [])

    def test_topic_and_decision_can_select_different_technical_references(self):
        post_info = {"title": "Fiber use case", "content": "CKB payments"}
        result = drafts.select_knowledge(self.tracker, "topic", "reply", post_info, "")
        self.assertEqual([row["heading"] for row in result], ["Fiber Network"])
        result = drafts.select_knowledge(self.tracker, "auto", "reply", post_info, "解释 Spore 的作用")
        self.assertEqual([row["heading"] for row in result], ["Spore 与 DOB"])
        result = drafts.select_knowledge(self.tracker, "off", "pre_review", post_info, "")
        self.assertEqual(result, [])
