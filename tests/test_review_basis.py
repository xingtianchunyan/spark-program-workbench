"""Public draft text must never expose internal attribution tags."""

import unittest

from spark_web.review_basis import clean_basis_markers, finish_draft


class BasisMarkerTests(unittest.TestCase):
    def assert_clean(self, source, expected):
        removed = []
        text = clean_basis_markers(source, removed=removed)
        self.assertEqual(text, expected)
        self.assertEqual(clean_basis_markers(text), text)
        self.assertEqual(clean_basis_markers(source), expected)
        cursor = 0
        kept = []
        for start, end in removed:
            self.assertTrue(cursor <= start < end <= len(source))
            kept.append(source[cursor:start])
            cursor = end
        self.assertEqual("".join(kept) + source[cursor:], expected)
        return removed

    def test_legacy_marker_rows_preserve_codepoint_offsets_and_markdown(self):
        before = "🙂 说明  \r\n  - **Example**\r\n\r\n"
        after = "  - Second\r\n\r\n\r\nBest,  \r\nxingtian"
        raw = before + "  [[ / BASIS ]]\r\n\r\n" * 6 + after
        spans = self.assert_clean(raw, before + after)
        self.assertEqual(spans, [(len(before), len(raw) - len(after))])
        self.assert_clean("  [[basis:C1]]\n\nFirst\n[[/basis]]\nSecond\n\n[[/BASIS]]", "First\nSecond")
        self.assert_clean("[[basis:C1]]\n\n[[/basis]]", "")

    def test_inline_spacing_and_other_brackets(self):
        self.assert_clean("A [[basis:P]] [[/basis]] sentence [[/basis]].", "A sentence.")
        self.assert_clean("[[ basis ： C1 ]] **强调** [[ / BaSiS ]]。", "**强调**。")
        text = "  [[nonbasis:1]] [[basis point]] [[/basisData]]\r\n\r\n\n# Title  \n"
        self.assertFalse(self.assert_clean(text, text))

    def test_repeated_closers_cannot_interrupt_rejection_or_detach_references(self):
        plan = dict(opening="Hi @example,", ending="Thanks.", signature="Best,\nxingtian",
                    writing={"position": "first", "candidates": ["tester"], "warnings": []},
                    proposal_rejection={"decision": "Decision."}, rejection_reasons_only=True,
                    draft_basis={"draft_context": {}})
        sources = {"C1": dict(label="Opinion · tester", text="拒绝"), "P": dict(label="Proposal")}
        model = ("[[thanks]] Thank you.\n[[basis:P]]\n\n"
                 "One concern.\n[[basis:C1]]\n\n"
                 "Another concern.\n[[basis:C1,P]]" + "\n\n[[/basis]]" * 6)
        result = finish_draft(plan, model, sources)
        self.assertEqual(result, "Hi @example,\n\nThank you.\n\nDecision.\n\nOne concern.\n\n"
                                 "Another concern.\n\nThanks.\n\nBest,\nxingtian")
        evidence = plan["draft_basis"]["paragraph_evidence"]
        self.assertEqual(evidence["paragraphs"][-1], {"text": "Another concern.", "source_ids": ["C1", "P"]})

    def test_paired_blocks_and_postfix_ids_coexist(self):
        plan = dict(opening="", ending="", signature="", draft_basis={})
        sources = {"C1": {}, "C2": {}}
        model = ("First.\n[[basis:C1]]\n\n"
                 "[[ BASIS : c2 ]]\n\nSecond.\n\nThird.\n\n[[ /basis ]]\n\n"
                 "[[basis:C1]]Inline[[/basis]] text.\n\nLast.\n\n[[basis:C2,Unknown]]\n\n[[/basis]]")
        body = finish_draft(plan, model, sources)
        self.assertEqual(body, "First.\n\nSecond.\n\nThird.\n\nInline text.\n\nLast.")
        evidence = plan["draft_basis"]["paragraph_evidence"]
        self.assertEqual([row["source_ids"] for row in evidence["paragraphs"]],
                         [["C1"], ["C2"], ["C2"], ["C1"], ["C2"]])

    def test_empty_body_after_private_markers_is_not_a_draft(self):
        plan = dict(opening="", ending="", signature="", draft_basis={})
        with self.assertRaises(ValueError):
            finish_draft(plan, "[[/basis]]\n\n[[/basis]]", {})
