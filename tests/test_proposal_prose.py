"""Committee decisions are controlled at composition, save and comment acceptance."""
import unittest

from spark_web import comment_rewrite, decision_guard, draft_templates, proposal_prose, review_basis


FIXED = draft_templates.proposal_rejection_lines("Example")["decision"]
REASON = "The new scope exceeds the grant's remit."
DECLINE = "We regret to inform you that we have decided not to move forward with the Example proposal at this time."


def doc():
    return {"draft_content": FIXED + "\n\n" + REASON,
            "basis": {"resolution": {"decision": "拒绝", "note": "超出资助范围。"},
                      "draft_context": {"kind": "reply", "fixed_decision": FIXED}}}


class ProposalProseTests(unittest.TestCase):
    def test_decline_paraphrases_keep_reasons_and_citations(self):
        for line in (DECLINE, "We have reviewed your proposal and decided against funding it at this time.",
                     "Unfortunately, we won’t be moving forward with your application.",
                     "We are declining your application.", "委员会决定拒绝该提案。"):
            with self.subTest(line=line):
                self.assertEqual(proposal_prose.clean(line + " " + REASON, "拒绝", fixed=FIXED), REASON)
        for start in ("[[decision]] We decline the proposal because ",
                      "The committee rejected the proposal as ",
                      "We decided not to support the proposal, since "):
            with self.subTest(start=start):
                content = start + "the new scope exceeds the grant's remit. Another concern is timing."
                self.assertEqual(proposal_prose.clean(content, "拒绝"), REASON + " Another concern is timing.")

    def test_markers_and_template_are_checked_after_assembly(self):
        basis = {"draft_context": {"kind": "reply"}, "resolution": {"decision": "拒绝"}}
        plan = dict(draft_context=basis["draft_context"], draft_basis=basis, opening="", ending="", signature="",
                    proposal_rejection={"decision": FIXED})
        raw = "[[reason]] The request is outside our remit.\n[[suggestion]] Consider a smaller pilot."
        result = review_basis.finish_draft(plan, raw, {})
        self.assertNotIn("[[", result)
        self.assertIn("Consider a smaller pilot.", result)
        plan["ending"] = "We are happy to move forward with your application."
        with self.assertRaisesRegex(ValueError, "待核对"):
            review_basis.finish_draft(plan, raw, {})

    def test_edits_do_not_freeze_wording_or_add_decisions(self):
        old = doc()
        for phrase in ("We support this approach to multisig signing.", "We cannot move forward with this testing plan.",
                       "The committee rejected the assumption that all users own a phone."):
            self.assertIsNone(decision_guard.validate_edit(old, FIXED + "\n\n" + phrase, human_edit=True))
        self.assertEqual(decision_guard.validate_edit(old, DECLINE + "\n\n" + REASON, human_edit=True), DECLINE)
        for bad in (FIXED, DECLINE, "We are pleased to approve your revised proposal.",
                    "We're happy to move forward with your application.", "Your application is pending."):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "待核对"):
                decision_guard.validate_edit(old, FIXED + "\n\n" + bad + "\n\n" + REASON, human_edit=True)
        duplicate = dict(old, draft_content=old["draft_content"] + "\n\n" + DECLINE)
        self.assertIsNone(decision_guard.validate_edit(duplicate, old["draft_content"], human_edit=True))

    def test_comment_cannot_introduce_second_decision_or_unsupported_referral(self):
        old = doc()
        note = {"quote": REASON, "start_offset": len(FIXED) + 2, "end_offset": len(old["draft_content"])}
        suggestion = "We suggest you apply to the Community Fund DAO."
        for message in (DECLINE, FIXED, suggestion, "[[reason]] " + REASON):
            with self.subTest(message=message), self.assertRaises(ValueError):
                comment_rewrite.validate_replacement(old, note, message, ai=True)
        for denial in ("The applicant plans to apply to the Community Fund DAO.",
                       "We don't suggest the Community Fund DAO.", "暂不建议转向社区基金。"):
            old["basis"]["resolution"]["note"] = denial
            with self.assertRaises(ValueError):
                comment_rewrite.validate_replacement(old, note, suggestion, ai=True)
        old["basis"]["resolution"]["note"] = "请考虑申请 Community Fund DAO。"
        self.assertEqual(comment_rewrite.validate_replacement(old, note, suggestion, ai=True), suggestion)
