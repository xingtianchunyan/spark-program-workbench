import json
import unittest
from unittest.mock import patch

from spark_web import comment_rewrite as edits, grant_quote


class CommentRewriteTests(unittest.TestCase):
    def setUp(self):
        self.credentials = self.enterContext(patch.object(
            edits.legacy, "ai_credentials", return_value=("kimi", "demo-key", "demo-model")))
        self.ai = self.enterContext(patch.object(edits.legacy, "tracker_module")).return_value.call_ai_api

    def draft(self, selection, left="", right="", instruction="精简措辞"):
        document = dict(draft_content=left + selection + right, basis={"note": "NOT_FOR_MODEL"},
                        comments=[{"body": "SECRET_COMMENT"}], history=[{"content": "OLD_DRAFT"}])
        comment = dict(start_offset=len(left), end_offset=len(left) + len(selection),
                       quote=selection, body=instruction, author="SECRET_AUTHOR")
        return document, comment

    def answer(self, replacement):
        self.ai.return_value = json.dumps({"replacement": replacement}), None

    def test_only_local_context_is_sent_and_selection_spacing_survives(self):
        left = "NOT_SELECTED\n\n" + "🌱" * 200 + "Please"
        right = "soon.\n \nNOT_SELECTED"
        doc, comment = self.draft("  provide us with a video\t", left, right)
        self.answer(" send a video ")
        self.assertEqual(edits.rewrite(doc, comment), "  send a video\t")
        self.ai.assert_called_once()
        provider, key, prompt, model = self.ai.call_args.args
        self.assertEqual((provider, key, model), ("kimi", "demo-key", "demo-model"))
        self.assertNotRegex(prompt, "NOT_FOR_MODEL|SECRET|OLD_DRAFT|NOT_SELECTED|demo-key")
        payload = json.loads(prompt.split("\n")[-1])
        self.assertEqual(payload["selection"], comment["quote"])
        self.assertEqual(payload["instruction"], comment["body"])
        self.assertEqual(payload["after"], "soon.")
        self.assertTrue(payload["before"].endswith("Please"))
        self.assertLess(len(payload["before"]), 200)
        self.assertEqual(doc["draft_content"], left + comment["quote"] + right)

    def test_no_guessing_on_detached_stale_or_bad_selection(self):
        document, comment = self.draft("First", "First. ", ".")
        for bad in (dict(start_offset=None), dict(start_offset=-1), dict(end_offset=500),
                    dict(quote="changed"), dict(start_offset=True)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "不匹配"):
                edits.rewrite(document, {**comment, **bad})
        self.ai.assert_not_called()

    def test_rewrite_fails_closed_without_a_valid_result(self):
        doc, comment = self.draft("This is old.", "Before. ", " After.")
        for bad in ("", None, 3, "This is old.", "精简措辞", "Before. Updated. After.", "Updated. After.",
                    "Updated.\n\nBest,\nxingtian", "Revised text: Updated.", "修改后：正文", "```Updated.```", "X [[/basis]]", "[[minutes]]SECRET",
                    "<think>reasoning</think>", "内部讨论\nSECRET", "X\u0000Y"):
            self.answer(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edits.rewrite(doc, comment)
        for bad in ("plain text", '{"replacement":"OK", "extra":"secret"}', '["OK"]', None):
            self.ai.return_value = bad, None
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edits.rewrite(doc, comment)

    def test_provider_errors_are_not_forwarded_or_mistaken_for_text(self):
        doc, comment = self.draft("Draft")
        self.credentials.side_effect = OSError("demo-key")
        with self.assertRaisesRegex(ValueError, "AI 配置") as error:
            edits.rewrite(doc, comment)
        self.assertNotIn("demo-key", str(error.exception))
        self.credentials.side_effect = None
        self.credentials.return_value = ("kimi", "", "demo-model")
        with self.assertRaisesRegex(ValueError, "设置"):
            edits.rewrite(doc, comment)
        self.ai.assert_not_called()
        self.credentials.return_value = ("kimi", "demo-key", "demo-model")
        self.ai.return_value = '{"replacement":"use me"}', "Provider failed with demo-key"
        for effect in (None, TimeoutError("demo-key")):
            self.ai.side_effect = effect
            with self.assertRaisesRegex(ValueError, "AI 改写失败") as error:
                edits.rewrite(doc, comment)
            self.assertNotIn("demo-key", str(error.exception))

    def test_private_notes_are_never_sent(self):
        for args in [("Draft.", "", "", "请优化\n仅供内部：SECRET"), ("Draft.", "Internal only\n", "")]:
            with self.assertRaisesRegex(ValueError, "内部"):
                edits.rewrite(*self.draft(*args))
        self.ai.assert_not_called()
        self.answer("New.")
        self.assertEqual(edits.rewrite(*self.draft("Draft.", right="\n仅供内部：SECRET")), "New.")
        self.assertNotIn("SECRET", self.ai.call_args.args[2])

    def test_direct_changes_accept_normal_numbers_and_large_selections_without_ai(self):
        for old, new in [("12 月 16 日", "12 月 17 日"), ("Post 2 videos", "Post 3 videos"),
                         ("CKB 2026-12-15", "CKB 2027-02-01"), ("测试覆盖率 20%", "测试覆盖率 60%"),
                         ("a" * 100_000, "b" * 100_000)]:
            self.assertEqual(edits.validate_replacement(*self.draft(old), new), new)
        for bad in ("", " ", "[[basis:C2]]", "x" * 100_001):
            with self.assertRaises(ValueError):
                edits.validate_replacement(*self.draft("Hello"), bad)
        self.credentials.assert_not_called()
        self.ai.assert_not_called()

    def test_approved_grant_amount_rate_and_total_are_immutable_even_for_one_digit(self):
        for zh in (True, False):
            text = grant_quote.funding_text("680", "0.0012", zh)
            for fragment in ("680", "0.0012", "566,667"):
                pos = text.index(fragment)
                doc, comment = self.draft(text[pos], text[:pos], text[pos+1:])
                doc["basis"]["draft_context"] = {"approval": {"amount": "680", "rate": "0.0012",
                                                               "ckb_total": "566667"}}
                with self.subTest(fragment=fragment, zh=zh), self.assertRaisesRegex(ValueError, "金额"):
                    edits.validate_replacement(doc, comment, "9")
            self.answer(text.replace("680", "700"))
            with self.assertRaisesRegex(ValueError, "金额"):
                edits.rewrite(*self.draft(text))
        for old, new in (("**500** USD", "500 CKB"), ("$1,200", "$1,300"), ("拨款 20%", "拨款 25%"),
                         ("ckb1" + "a"*60, "ckb1" + "b"*60), ("0x" + "a"*64, "0x" + "b"*64)):
            with self.subTest(old=old), self.assertRaises(ValueError):
                edits.validate_replacement(*self.draft(old), new)

    def test_guard_structured_and_model_percentages(self):
        doc, comment = self.draft("20%")
        doc["basis"]["draft_context"] = {"approval": {"schedule": "standard"}}
        with self.assertRaisesRegex(ValueError, "比例"):
            edits.validate_replacement(doc, comment, "60%")
        self.answer("60%")
        with self.assertRaisesRegex(ValueError, "比例"):
            edits.rewrite(*self.draft("20%"))

    def test_legacy_grant_confirmation_changes_only_the_selected_amount(self):
        doc, comment = self.draft("$500,", "The committee approved **", " paid in CKB**.\n\n"
                                  "Please report the observed success rate and price trends.", "400")
        doc["basis"].update(resolution={"budget": "$500"}, draft_context={
            "materials": {"ckb_price_usd": "0.0012"}, "minutes_summary": "建议 $500"})
        change = edits.usd_change(doc, comment)
        self.assertEqual(change, {"before": "$500", "after": "$400", "replacement": "$400,"})
        self.assertEqual(edits.validate_replacement(doc, comment, "$400,", confirmed_usd=True), "$400,")
        for replacement, flags in [("$400,", {}), ("$400,", {"confirmed_usd": 1}),
                                   ("$400,", {"confirmed_usd": True, "ai": True}),
                                   ("400", {"confirmed_usd": True}), ("$400", {"confirmed_usd": True}),
                                   ("$401,", {"confirmed_usd": True}), ("400 CKB,", {"confirmed_usd": True})]:
            with self.subTest(replacement=replacement, flags=flags), self.assertRaisesRegex(ValueError, "金额"):
                edits.validate_replacement(doc, comment, replacement, **flags)
        self.assertEqual(doc["basis"]["resolution"]["budget"], "$500")
        self.assertIn("**$500, paid in CKB**", doc["draft_content"])
        self.ai.assert_not_called()

    def test_dollar_preview_preserves_original_currency_and_selection_boundaries(self):
        for selection, left, right, body, before, after, expected in [
            ("500", "**$", ", paid in CKB**", "400 USD", "$500", "$400", "400"),
            ("500", "**", "** USD", "$400", "500 USD", "400 USD", "400"),
            ("500 美元，", "资助 ", "分期发放", "改为 400", "500 美元", "400 美元", "400 美元，"),
            (" US$1,500.25. ", "Grant", "Thanks.", "1200.50", "US$1,500.25", "US$1,200.50", " US$1,200.50. "),
            ("**USD 500**", "At ", ".", "400 美元", "USD 500", "USD 400", "**USD 400**"),
        ]:
            with self.subTest(selection=selection):
                doc, comment = self.draft(selection, left, right, body)
                self.assertEqual(edits.usd_change(doc, comment), dict(before=before, after=after, replacement=expected))
                self.assertEqual(edits.validate_replacement(doc, comment, expected, confirmed_usd=True), expected)

    def test_confirmation_is_not_a_general_payment_override(self):
        for selection, left, right in [
            ("500", "", ""), ("500", "A$", ""), ("500", "USDT ", ""), ("500", "CKB ", ""),
            ("500", "$1,", ""), ("500", "$", ".50"), ("500", "$", ",000"), ("5", "$", "00"),
            ("500", ".", " USD"), ("$500", "10 * ", ""), ("$500", "", " x 20%"),
            ("$500", "", " ÷ 0.001"), ("$500", "Price: ", ""), ("500 USD", "", " per CKB"),
            ("$500", "", "/CKB"), ("500 USD", "", " ≈ 10 BTC"), ("$500", "", "\n\nTotal 500,000 CKB"),
            ("$500 and $200", "", ""), ("500 USDC", "", ""), ("500 CKB", "", ""), ("20%", "拨款", ""),
            ("ckb1" + "a"*60, "", ""), ("0x" + "a"*64, "", ""),
        ]:
            with self.subTest(text=left+selection+right):
                doc, comment = self.draft(selection, left, right, "400")
                self.assertIsNone(edits.usd_change(doc, comment))
        for body in (".40", ",400", "0.001", "0", "-400", "400%", "400 USDT", "400 or 500", "500.00"):
            self.assertIsNone(edits.usd_change(*self.draft("$500", instruction=body)), body)
        for old, new in [("0x" + "a"*64, "0x" + "b"*64), ("ckb1" + "a"*60, "ckb1" + "b"*60),
                         ("500 CKB", "400 CKB"), ("1.25 USD per CKB", "1.23 USD per CKB")]:
            with self.assertRaisesRegex(ValueError, "金额"):
                edits.validate_replacement(*self.draft(old, instruction=new), new, confirmed_usd=True)
        doc, comment = self.draft("$500", instruction="400")
        self.assertIsNone(edits.usd_change(doc, dict(comment, start_offset=None)))
        for context in ({"approval": {"rate": "0.001", "ckb_total": "500000"}},
                        {"materials": {"payment": {"amount": "500"}}}):
            doc["basis"]["draft_context"] = context
            self.assertIsNone(edits.usd_change(doc, comment))
            with self.assertRaisesRegex(ValueError, "金额"):
                edits.validate_replacement(doc, comment, "$400", confirmed_usd=True)

    def test_entire_document_only_when_selected(self):
        old = "Dear builder,\n\n" + "a" * 5000 + "\n\nBest,"
        new = "Dear builder,\n\nProgress is clear.\n\nThank you.\n\nBest,"
        self.answer(new)
        self.assertEqual(edits.rewrite(*self.draft(old)), new)
        self.assertIn("a"*5000, self.ai.call_args.args[2])

    def test_paragraph_insertion_ignores_selection_whitespace_and_retains_language(self):
        doc, note = self.draft("\nTwo local users tested the device.\n", "Hi 🌱,\n", "\nBest,")
        self.answer("两人体验了装置。")
        with self.assertRaisesRegex(ValueError, "语言"):
            edits.insert_paragraph(doc, note, "after", ai=True)
        self.answer("Two users participated.")
        for position in ("before", "after"):
            offset, splice, applied = edits.insert_paragraph(doc, note, position, ai=True)
            expected = ["Hi 🌱,", note["quote"].strip(), "Best,"]
            expected.insert(1 if position == "before" else 2, applied)
            original = doc["draft_content"]
            self.assertEqual(original[:offset]+splice+original[offset:], "\n\n".join(expected))
        chinese, note = self.draft("仅有两人参与了测试。")
        with self.assertRaisesRegex(ValueError, "语言"):
            edits.insert_paragraph(chinese, note, "before", ai=True)

    def test_fixed_funding_may_be_followed_but_not_rewritten_or_split(self):
        doc, note = self.draft("192 USD", "Intro.\n\nApproved.\n\n", "\n\nBest,", "Tests were reproducible.")
        doc["basis"]["draft_context"] = {"fixed_funding": "Approved.\n\n192 USD"}
        with self.assertRaisesRegex(ValueError, "整段前后"):
            edits.rewrite(doc, note)
        self.ai.assert_not_called()
        start, part, _ = edits.insert_paragraph(doc, note, "before", ai=False)
        self.assertEqual(start, len("Intro.\n\n"))
        self.assertEqual(part, "Tests were reproducible.\n\n")
