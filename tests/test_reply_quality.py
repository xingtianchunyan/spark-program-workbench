"""Exercise liaison generation against public, synthetic review records only."""
import unittest

from spark_web import draft_situations, execution_replies, reply_brief, reply_quality, review_basis


def make_plan(note="建议优化界面；委员会暂不协助推广；请补充演示。", scene="final", language="en"):
    resolution = dict(project="Alpha", review_scene=scene, decision="待补充说明", note=note,
                      weekly_phase="in_progress", checklist="铸造速度较慢。")
    situation = draft_situations.build(["In-Progress"], resolution=resolution)
    fixed = execution_replies.fixed_decision(resolution, situation["reply_options"], language)
    writing = dict(role="xingtianchunyan", warnings=[], candidates=[], position="first")
    context = dict(kind="reply", draft_situation=situation, writing=writing, fixed_decision=fixed)
    plan = dict(post={"title": "Spark Program | Alpha: Music"}, is_pre_review=False, writing=writing,
                draft_context=context, draft_basis=dict(resolution=resolution, draft_context=context),
                opening="Hi @tester,", ending="", signature="Best,\nxingtian")
    context["reply_brief"] = reply_brief.build(plan, {})
    return plan


def finish(plan, body):
    return review_basis.finish_draft(plan, body, review_basis.generation_sources(plan))


class ReplyQualityTests(unittest.TestCase):
    def test_shared_subject_restatement_leaves_one_decision_and_the_verified_observation(self):
        p = make_plan()
        echo = ("The committee has reviewed the current state of the project and needs some clarification "
                "before it can complete the final review.")
        observation = "Minting takes a long time."
        draft = finish(p, echo + "\n[[basis:D]]\n\n" + observation + "\n[[basis:V1]]")
        self.assertEqual(draft.count("final review"), 1)
        self.assertNotIn("current state", draft)
        self.assertIn(observation, draft)
        self.assertEqual([row["source_ids"] for row in p["draft_basis"]["paragraph_evidence"]["paragraphs"]],
                         [["D"], ["V1"]])
        with self.assertRaisesRegex(ValueError, "缺少"):
            finish(make_plan(), echo)

    def test_decision_scope_and_subject_do_not_depend_on_a_single_preamble(self):
        final = make_plan()["draft_context"]["draft_situation"]
        milestone = make_plan(scene="milestone")["draft_context"]["draft_situation"]
        for line in (
                "After reviewing your submission, we need further clarification before we can conclude the final review.",
                "We've reviewed the current state of your project and still need clarification to finish our final review.",
                "We have reviewed your project but cannot yet complete the final review.",
                "Further details are required before the committee can finalise the final assessment.",
                "Before we can complete our final review, we need more information.",
                "The final review remains pending clarification.",
                "委员会已审阅项目当前情况，仍需要一些进一步说明，才能完成结项评审。"):
            with self.subTest(line=line):
                self.assertTrue(reply_quality.has_review_echo(line, final))
                self.assertFalse(reply_quality.has_review_echo(line, milestone))
                self.assertEqual(reply_quality.without_echo(line, final), "")
                self.assertEqual(reply_quality.without_echo(line, milestone), line)
        prefix = "The committee has reviewed the current state of the project and cannot finish the milestone review"
        self.assertEqual(reply_quality.without_echo(prefix + " because the demo failed.", milestone), "The demo failed.")
        self.assertEqual(reply_quality.without_echo(prefix + ".", final), prefix + ".")

    def test_review_only_paraphrases_can_be_flagged_without_deleting_them(self):
        final = make_plan()["draft_context"]["draft_situation"]
        other = make_plan(scene="milestone")["draft_context"]["draft_situation"]
        for line in ("We are waiting for more information before moving forward with the final review.",
                     "The final review is still awaiting clarification.",
                     "在完成结项评审之前，我们还需要进一步说明。"):
            with self.subTest(line=line):
                self.assertEqual(reply_quality.without_echo(line, final), line)
                self.assertTrue(reply_quality.has_review_echo("A different point.\n\n" + line, final))
                self.assertFalse(reply_quality.has_review_echo(line, other))
                self.assertFalse(reply_quality.has_review_echo(line, dict(final, conclusion={"id": "completed"})))
        for detail in ("The final review is awaiting information from the wallet team.",
                       "We’ve reviewed the current state of the wallet and cannot yet complete the final review.",
                       "The final review is pending until Friday.", "We need clarification on minting for the final review.",
                       "The final review is not pending.", "We need clarification before we can complete the M3 review.",
                       "在完成结项评审之前，我们还需要你说明具体的测试结果。"):
            with self.subTest(detail=detail):
                self.assertEqual(reply_quality.without_echo(detail, final), detail)
                self.assertFalse(reply_quality.has_review_echo(detail, final))

    def test_final_echo_removed_but_arrangement_and_qualification_preserved(self):
        p = make_plan()
        explanation = ("The project is not yet in a position for the committee to assist with promotion, "
                       "and further clarification and refinements are required before a conclusion can be reached.")
        body = ("The committee has reviewed the final submission for Alpha and concluded that the final review "
                "cannot be completed at this stage.\n[[basis:D]]\n\n"
                + explanation + "\n[[basis:N1]]\n\nSpecifically, the following points were noted:\n\n"
                "Minting takes a while.\n[[basis:V1]]\n\n"
                "Please address these points and provide the necessary clarifications "
                "so the committee can proceed with the final review.\n[[basis:N1]]")
        draft = finish(p, body)
        self.assertNotIn("has reviewed", draft)
        self.assertIn(explanation, draft)
        self.assertEqual(draft.count(p["draft_context"]["fixed_decision"]), 1)
        self.assertNotIn("[[", draft)
        self.assertIn("会议记录式", str(p["writing"]["warnings"]))
        self.assertIn("委员会安排", str(p["writing"]["warnings"]))
        evidence = p["draft_basis"]["paragraph_evidence"]["paragraphs"]
        self.assertEqual([i["source_ids"] for i in evidence], [["D"], ["N1"], ["V1"], ["N1"]])

    def test_keep_original_reason_and_merge_only_identical_paragraphs(self):
        p = make_plan()
        reason = "The test did not cover **v1.2**."
        body = ("We cannot yet complete the final review because the test did not cover **v1.2**.\n"
                "[[basis:V1]]\n\nThe final review is pending.\n[[basis:P]]\n\n"
                + reason + "\n[[basis:N1]]\n\nCould you show us the demo?\n[[basis:N1]]")
        draft = finish(p, body)
        self.assertEqual(draft.count(reason), 1)
        self.assertNotIn("pending", draft)
        self.assertNotIn("cannot", draft)
        evidence = p["draft_basis"]["paragraph_evidence"]
        self.assertEqual(evidence["paragraphs"][1], dict(text=reason, source_ids=["V1", "N1"]))
        self.assertNotIn("P", evidence["sources"])

    def test_preserve_chinese_and_english_evidence(self):
        p = make_plan(language="zh")
        draft = finish(p, "目前我们无法完成结项评审，因为还无法核实演示结果。能请你补充吗？\n[[basis:N1]]")
        self.assertEqual(draft.count("结项评审"), 1)
        self.assertIn("还无法核实演示结果。能请你补充吗？", draft)
        p = make_plan(scene="milestone")
        draft = finish(p, "We need more information to complete the milestone review. Could you share a demo?\n[[basis:N1]]")
        self.assertEqual(draft.count("milestone review"), 1)
        self.assertIn("Could you share a demo?", draft)

    def test_detached_citations_never_move_to_a_different_paragraph_after_cleanup(self):
        for echo in ("The final review is pending.", make_plan()["draft_context"]["fixed_decision"]):
            p = make_plan()
            finish(p, "Minting took a while.\n\nCould you share a demo?\n[[basis:N1]]\n\n"
                      + echo + "\n\n[[basis:P]]\n\nMinting took a while.\n\n[[basis:V1]]")
            evidence = p["draft_basis"]["paragraph_evidence"]
            self.assertEqual([i["source_ids"] for i in evidence["paragraphs"]], [["D"], ["V1"], ["N1"]])

    def test_never_remove_foreign_scopes_or_substantive_qualifiers(self):
        situation = make_plan()["draft_context"]["draft_situation"]
        for text in ("We cannot complete the milestone review.",
                     "The committee has reviewed the final submission for Beta and concluded that the final review "
                     "cannot be completed at this stage.",
                     "The final review is pending a security assessment.",
                     "We cannot complete the final review as of today.",
                     "We cannot complete the final review because of the missing demo.",
                     "We cannot complete the final review until Monday.",
                     "Could you explain why the final review is pending?"):
            with self.subTest(text=text):
                self.assertEqual(reply_quality.without_echo(text, situation, "Alpha"), text)
                self.assertFalse(reply_quality.has_review_echo(text, situation, "Alpha"))

    def test_generic_decision_and_greeting_are_not_reasons(self):
        for body in ("The final review remains pending.", "Hi @tester,\n\nWe cannot complete the final review.",
                     "Thank you for the submission.\n\nThe final review is on hold."):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "缺少"):
                finish(make_plan(), body)

    def test_assignment_of_committee_tasks_or_suggestions_to_applicant_is_blocked(self):
        for body in ("Improving the UI is required for acceptance.", "You **must** promote the project.",
                     "You must improve the interface.", "推广是结项的必要条件。", "申请人必须优化界面。",
                     "Promotion is optional, but you must improve the interface."):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "强制要求"):
                finish(make_plan(), body + "\n[[basis:N1]]")
        with self.assertRaisesRegex(ValueError, "验收条件"):
            finish(make_plan("建议给文档添加示例。"), "New examples are required for acceptance.\n[[basis:N1]]")

    def test_authorized_conditions_and_explicit_negation(self):
        for note, body in (("结项前必须修复界面。", "Fixing the interface is required for acceptance."),
                           ("请补充演示；建议优化界面。", "You must provide a demo, and we suggest simplifying the UI."),
                           ("建议优化界面。", "A new UI is not a requirement for acceptance."),
                           ("建议优化界面。", "改善界面不作为验收条件。")):
            with self.subTest(body=body):
                p = make_plan(note)
                self.assertIn(body, finish(p, body + "\n[[basis:N1]]"))
                self.assertFalse(p["writing"]["warnings"])

    def test_private_markers_placeholder_and_existing_funding_guard(self):
        for body in ("Could you share [specific detail]?", "[[review]]", "[[minutes]]Internal", "［［review］］",
                     "Internal only: sensitive", "The committee has paid you 200 CKB."):
            p = make_plan()
            p["draft_context"]["liaison_style"] = {"guide": "How about [specific detail]?"}
            with self.subTest(body=body), self.assertRaises(ValueError):
                finish(p, body + "\n[[basis:N1]]")
        p = make_plan()
        p["draft_context"]["liaison_style"] = {"guide": "How about [demo]?"}
        self.assertIn("[demo]", finish(p, "Could you share the [demo](https://example.org)?\n[[basis:N1]]"))

    def test_bad_references_warn_without_inventing_evidence(self):
        p = make_plan()
        finish(p, "The applicant should provide a demo.\n[[basis:UNKNOWN]]\n\n"
                  "The applicant needs to share a screenshot.")
        warnings = p["draft_context"]["writing"]["warnings"]
        self.assertEqual(len(warnings), 2)
        self.assertIn("没有标注有效依据", str(warnings))
        self.assertEqual(list(p["draft_basis"]["paragraph_evidence"]["sources"]), ["D"])

    def test_do_not_apply_style_to_other_people_or_deterministic_notices(self):
        for context in (dict(kind="reply", materials={"payment": {"amount": "1"}}), dict(kind="report"),
                        dict(kind="pre_review")):
            self.assertFalse(reply_quality.applies(context, {"role": "xingtianchunyan"}))
        self.assertFalse(reply_quality.applies(dict(kind="reply", reply_brief={}), None))
        self.assertFalse(reply_quality.applies(dict(kind="reply", signer={"account": "other"}),
                                                {"role": "xingtianchunyan"}))
        p = make_plan()
        p["writing"]["role"] = "other"
        self.assertIn("The final review is pending.", finish(p, "The final review is pending."))

    def test_liaison_without_a_formal_writing_plan_gets_visible_warnings(self):
        p = make_plan()
        del p["writing"], p["draft_context"]["writing"]
        p["draft_context"]["style_character"] = "xingtianchunyan"
        finish(p, "Minting is slow.\n[[basis:V1]]")
        self.assertIn("正文未引用 N1", str(p["draft_context"]["quality_warnings"]))

    def test_p_source_fallback_uses_repaired_title_but_never_rewrites_excerpt(self):
        p = make_plan()
        title = "[Spark Program] AlpSpark Program | Alpha: Music"
        p["post"]["title"] = title
        self.assertEqual(review_basis.generation_sources(p)["P"]["text"], "Alpha")
        p["draft_context"]["materials"] = {"proposal_excerpt": "Original proposal text"}
        self.assertEqual(review_basis.generation_sources(p)["P"]["text"], "Original proposal text")
        self.assertEqual(p["post"]["title"], title)
