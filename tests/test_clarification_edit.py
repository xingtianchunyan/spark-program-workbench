"""Manual rewording can preserve an outstanding review without granting other powers."""
from copy import deepcopy
import unittest

from spark_web import comment_rewrite, decision_guard, execution_replies
from spark_web.execution_decisions import reply_options


def document(scene="final", **details):
    resolution = dict(decision="待补充说明", review_scene=scene, note="请补充说明。", **details)
    original = execution_replies.fixed_decision(resolution, reply_options(resolution), "en")
    context = dict(fixed_decision=original, draft_situation={"recorded_decision": resolution["decision"]})
    return dict(draft_content=f"Hi @tester,\n\n{original}\n\nCould you explain the delay?",
                basis=dict(resolution=resolution, draft_context=context))


HUMAN = ("The committee has reviewed the current implementation and would like to see "
         "a few improvements before completing its final review.")


class ClarificationEditTest(unittest.TestCase):
    def test_existing_draft_can_be_reworded_twice_without_mutating_the_input(self):
        doc = document()
        snapshot = deepcopy(doc)
        updated = ("Hi @tester,\n\n" + HUMAN + "\n\n"
                   "- The process, which takes up to 10 minutes, is still too slow.\n"
                   "- We encountered issues when connecting the wallet.\n"
                   "- The UI/UX needs further refinement, and the committee would be very happy to help.\n\n"
                   "Regarding promotion, we recommend revisiting the discussion once the user experience "
                   "has been further improved.\n\nBest,\nxingtian")
        new = decision_guard.validate_edit(doc, updated, human_edit=True)
        self.assertEqual(new, HUMAN)
        self.assertEqual(doc, snapshot)
        doc["draft_content"] = updated
        doc["basis"]["draft_context"]["fixed_decision"] = new
        changed = HUMAN.replace("a few", "some")
        self.assertEqual(decision_guard.validate_edit(doc, updated.replace(HUMAN, changed), human_edit=True), changed)
        self.assertIsNone(decision_guard.validate_edit(doc, updated.replace("10 minutes", "8 minutes"), human_edit=True))

    def test_direct_and_chinese_variants_retain_the_review_subject(self):
        for text in ("Before we wrap up the final review, we’d like to clarify a few things with you.",
                     "Before we wrap up the final review, there are two things we’d like to check with you.",
                     "We need more information before we can finish our final review.",
                     "The final review is pending clarification.",
                     "结项评审结束前，我们还想和你确认几个问题。",
                     "在完成结项评审之前，希望能先改进这些地方。",
                     "委员会需要补充说明才能完成结项评审。"):
            with self.subTest(text=text):
                self.assertEqual(decision_guard.validate_edit(document(), text, human_edit=True), text)

    def test_milestones_keep_their_stage_and_number(self):
        doc = document("milestone", milestone_id="M2")
        for text in ("Before we wrap up the M2 review, we’d like to clarify a few things with you.",
                     "M2 评审结束前，我们还想确认几个问题。"):
            self.assertEqual(decision_guard.validate_edit(doc, text, human_edit=True), text)
        for text in (HUMAN, "The milestone review is pending clarification.",
                     "Before we wrap up the M3 review, please explain this.",
                     "M2 和 M3 评审结束前，我们还想确认几个问题。"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                decision_guard.validate_edit(doc, text, human_edit=True)

    def test_cannot_remove_reverse_or_duplicate_the_decision(self):
        for text in ("Thanks for the update.", "The committee has reviewed the latest implementation.",
                     "The milestone review is pending clarification.", "The final review is complete.",
                     "~~" + HUMAN + "~~", "> " + HUMAN, HUMAN + "\n\n" + HUMAN,
                     HUMAN.replace("would like", "would not like"),
                     "We no longer need clarification before completing our final review.",
                     "The committee does not need more information before completing the final review.",
                     "We would like improvements after completing our final review."):
            with self.subTest(text=text), self.assertRaises(ValueError):
                decision_guard.validate_edit(document(), text, human_edit=True)

    def test_neither_decision_nor_adjacent_prose_can_introduce_terms(self):
        for text in ("We completed the final review.", "The committee has finished its final review.",
                     "We accept this project.", "You will receive 20%.", "You will receive the remaining grant.",
                     "委员会已完成本次结项评审。", "本轮结项审核已结束。", "We approved it.", "We have accepted the project.", "The project is closed.",
                     "The final review has been completed.", "The committee rejects this proposal.",
                     "We have paid the grant.", "We will release the funds.", "We will pay you $500.",
                     "We will disburse 20%.", "500 CKB", "You must redesign the UI.",
                     "UI changes are required for acceptance.", "结项已通过。", "项目已关停。",
                     "项目已拒绝。", "委员会将支付 500 美元。", "界面优化是验收条件。"):
            for separator in (" ", "\n\n"):
                with self.subTest(text=text, separator=separator), self.assertRaises(ValueError):
                    decision_guard.validate_edit(document(), HUMAN + separator + text, human_edit=True)

    def test_wallet_errors_are_not_review_outcomes(self):
        for detail in ("JoyID rejected the signing prompt.", "The user rejected the wallet request.",
                       "钱包拒绝签名。", "建议确认钱包付款功能。"):
            with self.subTest(detail=detail):
                result = decision_guard.validate_edit(document(), HUMAN + "\n\n" + detail, human_edit=True)
                self.assertEqual(result, HUMAN)

    def test_ai_and_other_resolutions_still_use_the_immutable_span(self):
        doc = document()
        fixed = doc["basis"]["draft_context"]["fixed_decision"]
        with self.assertRaises(ValueError):
            decision_guard.validate_edit(doc, HUMAN)
        start = doc["draft_content"].index(fixed)
        comment = dict(start_offset=start, end_offset=start+len(fixed), quote=fixed)
        with self.assertRaises(ValueError):
            comment_rewrite.validate_replacement(doc, comment, HUMAN, ai=True)
        funded = document()
        funded["basis"]["draft_context"]["fixed_funding"] = "$400"
        with self.assertRaises(ValueError):
            decision_guard.validate_edit(funded, HUMAN, human_edit=True)
        doc["basis"]["resolution"]["decision"] = "通过并结项"
        with self.assertRaises(ValueError):
            decision_guard.validate_edit(doc, HUMAN, human_edit=True)
