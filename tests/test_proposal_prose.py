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

    def test_referral_matches_mixed_script_minutes_in_generation_and_rewrites(self):
        old = doc()
        note = {"quote": REASON, "start_offset": len(FIXED) + 2, "end_offset": len(old["draft_content"])}
        advice = "We suggest you apply to the Community Fund DAO."
        for source in ("项目规模过大，建议去Community Fund DAO 申请", "建议向Community Fund DAO申请",
                       "建议申请人去**Community\u00a0Fund  DAO**申请", "项目不适合Spark，建议去社区基金申请",
                       "建议对方向Ｃｏｍｍｕｎｉｔｙ Ｆｕｎｄ ＤＡＯ申请", "We recommend the applicant apply to Community Fund DAO."):
            with self.subTest(source=source):
                old["basis"]["resolution"]["note"] = source
                self.assertEqual(comment_rewrite.validate_replacement(old, note, advice, ai=True), advice)
                self.assertEqual(proposal_prose.check_referral("建议去Community Fund DAO申请。",
                                 {"N1": {"text": "范围过大"}, "C2": {"text": source}}), ["C2"])

    def test_referral_cannot_be_inferred_from_mentions_or_unconfirmed_sources(self):
        advice = "建议去Community Fund DAO申请。"
        for source in ("不建议去Community Fund DAO申请", "是否建议去社区基金", "建议去Community Fund DAO申请？",
                       "建议申请社区基金，待确认", "申请人建议去Community Fund DAO申请",
                       "内部备注：建议转向社区基金", "拒绝。仅供核对，不得转化为本轮要求。建议转向社区基金",
                       "建议去OtherCommunity Fund DAO申请", "建议去Community Fund DAOProxy申请",
                       "建议缩小范围。Community Fund DAO", "Community Fund DAO；建议改进", "请考虑申请Nervos DAO"):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "社区基金"):
                proposal_prose.check_referral(advice, {"C1": {"text": source}, "F": {"text": advice}})
        with self.assertRaisesRegex(ValueError, "社区基金"):
            proposal_prose.check_referral(advice, {"N1": {"text": "不建议转向社区基金"}, "C1": {"text": advice}})
        with self.assertRaisesRegex(ValueError, "社区基金"):
            proposal_prose.check_referral(advice, {k: {"text": advice} for k in ("D", "F", "P", "K1", "S1")})

    def test_external_submission_is_checked_and_deduplicated_across_slots(self):
        external = "We recommend you submit a revised proposal to the Community Fund DAO."
        internal = "We recommend you submit a revised proposal to Spark."
        basis = {"draft_context": {"kind": "reply"}, "resolution": {"decision": "拒绝"}}
        plan = dict(draft_context=basis["draft_context"], draft_basis=basis, opening="", ending="", signature="",
                    proposal_rejection={"decision": FIXED}, rejection_reasons_only=True,
                    writing=dict(candidates=[], position="first", warnings=[]))
        output = (f"{REASON} {internal}\n[[basis:N1]]\n\n[[suggestion]] {external}\n[[basis:F]]"
                  f"\n\n[[closing]] {external}")
        sources = {"N1": {"text": "范围过大"}, "F": {"text": external}}
        with self.assertRaisesRegex(ValueError, "社区基金"):
            review_basis.finish_draft(plan, output, sources)
        sources["N2"] = {"text": "建议去Community Fund DAO申请"}
        result = review_basis.finish_draft(plan, output, sources)
        self.assertEqual(result.count(external), 1)
        self.assertNotIn(internal, result)
        self.assertIn(dict(text=external, source_ids=["N2"]), basis["paragraph_evidence"]["paragraphs"])
