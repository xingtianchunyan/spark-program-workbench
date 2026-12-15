"""Offline tests for the two Tk approval drafting entry points."""
import time
import unittest
from unittest.mock import Mock, patch

import spark_task_tracker as desktop
from spark_web import grant_quote


class DesktopGrantTests(unittest.TestCase):
    def test_approval_preview_and_prompt_use_three_sections(self):
        name = "Approved (通过通知)"
        template = desktop.TEMPLATES[name]["template"]
        opening, _ = template.split("1. Funding & Wallet Address")
        for token in ("[核定金额]", "[起草时单价]", "[整数总额]"):
            self.assertIn(token, opening)
        with (patch.object(desktop, "retrieve_knowledge_context", return_value=""),
              patch.object(desktop, "route_phrasing_sections", return_value="")):
            prompt = desktop.SparkTaskTracker._build_kimi_prompt(
                None, name, "", template, {"title": "Demo"}, resolution_info="仅压缩预算")
        instructions = prompt.split("## 任务要求")[-1]
        for text in (template, instructions):
            self.assertIn("1. Funding & Wallet Address", text)
            self.assertIn("2. Weekly Sync", text)
            self.assertIn("3. Proposal Content Lock", text)
            self.assertNotRegex(text, "4[.] Proposal|Scope / Conditions|四项通知")
        self.assertIn("不能把单个委员", instructions)
        self.assertIn("不得据此推断交付", instructions)
        self.assertEqual(instructions.count("[[GRANT]]"), 1)

    def test_opening_has_verified_quote_and_selected_schedule_only(self):
        funding = grant_quote.funding_text("400", "0.001")
        header = "1. Funding & Wallet Address"
        approval = "Hi @builder,\n\nThe committee has conditionally approved Demo."
        draft = approval + "\n[[GRANT]]\n\n" + header + "\nPlease share your address.\n\n2. Weekly Sync"
        for source in (draft, draft.replace("[[GRANT]]", ""), draft.replace("[[GRANT]]", "").replace(header, header+"\n[[GRANT]]")):
            rewritten = desktop._insert_grant(source, funding, desktop._GRANT_SCHEDULES[1].format(first=20, rest=80))
            opening, section = rewritten.split(header)
            self.assertEqual(opening.strip(), approval + " " + funding)
            self.assertNotIn("[[GRANT]]", rewritten)
            self.assertEqual(rewritten.count(funding), 1)
            for token in ("20%", "80%", "milestones", "Please share your address."):
                self.assertIn(token, section)
        self.assertNotIn("%", desktop._insert_grant(draft, funding, ""))
        with self.assertRaises(ValueError):
            desktop._insert_grant(draft + "\nWe have paid 30%.", funding, "")

    def test_desktop_schedule_requires_confirmation_and_can_be_omitted(self):
        app = Mock()
        app.root.after.side_effect = lambda delay, fn: fn()
        start = Mock()
        with (patch.object(desktop.simpledialog, "askinteger") as select,
              patch.object(desktop.threading, "Thread") as worker,
              patch.object(desktop, "_confirmed_grant", return_value="verified"),
              patch.object(grant_quote, "preview", return_value={"quote": None})):
            worker.return_value.start.side_effect = lambda: worker.call_args.kwargs["target"]()

            def run(*choices):
                select.reset_mock()
                select.side_effect = choices
                start.reset_mock()
                desktop.SparkTaskTracker._with_grant(app, Mock(), "Approved (通过通知)", "Demo", start)
                self.assertEqual(select.call_count, len(choices))
                self.assertEqual(select.call_args_list[0].kwargs["initialvalue"], 1)

            for answers in ([None], [1, None], [2, None]):
                run(*answers)
                start.assert_called_once_with(None)
                worker.assert_not_called()
            for mode, first in ((1, 20), (1, 30), (2, 40), (1, 1), (2, 99)):
                run(mode, first)
                choices = select.call_args.kwargs
                self.assertEqual((choices["initialvalue"], choices["minvalue"], choices["maxvalue"]), (20, 1, 99))
                schedule = start.call_args.args[1]
                self.assertIn(f"{first}%", schedule)
                self.assertIn(f"remaining {100-first}%", schedule)
                self.assertIn("milestones" if mode == 1 else "progresses", schedule)
            run(3)
            start.assert_called_once_with("verified", "")
            desktop.SparkTaskTracker._with_grant(app, Mock(), "[zz] 通过通知", "Demo", start)
            start.assert_called_with("verified", None)
            self.assertEqual(select.call_count, 1)

    def test_amount_confirmation_shows_custom_split_but_does_not_repeat_it_in_opening(self):
        schedule = desktop._GRANT_SCHEDULES[1].format(first=25, rest=75)
        with (patch.object(desktop.simpledialog, "askstring", side_effect=["600", "0.001"]),
              patch.object(desktop.messagebox, "askyesno", return_value=True) as confirm):
            grant = desktop._confirmed_grant(None, "Demo", None, schedule)
        self.assertIn(schedule, confirm.call_args.args[1])
        self.assertIn("600,000 CKB", grant)
        self.assertNotIn("%", grant)

    def test_notice_uses_confirmed_amount_and_fresh_quote(self):
        dialog = desktop.simpledialog
        quote = {"source": "CoinGecko", "rate": "0.001171", "as_of": int(time.time())}
        with patch.object(grant_quote, "fetch_quote", return_value=quote):
            observed = grant_quote.preview()["quote"]
        with (patch.object(dialog, "askstring", side_effect=["680", "0.001171"]) as ask,
              patch.object(desktop.messagebox, "askyesno", return_value=True)):
            text = desktop._confirmed_grant(None, "Demo", observed)
        self.assertEqual(ask.call_args.kwargs["initialvalue"], "0.001171")
        for token in ("680 USD", "0.001171 USD", "580,700 CKB"):
            self.assertIn(token, text)
        for marker in ("   [[GRANT]]\n", ""):
            draft = "2. Funding & Wallet Address\n" + marker + "Please share a CKB wallet address.\n3. Weekly Updates"
            output = desktop._insert_grant(draft, text)
            self.assertEqual(output.count(text), 1)
            self.assertLess(output.index(text), output.index("3. Weekly"))
            self.assertNotIn("[[GRANT]]", output)
        for conflict in ("Approved.", "[[GRANT]]\n[[GRANT]]", "[[GRANT]]\nPay 900 USD.", "99 CKB\n[[GRANT]]"):
            with self.assertRaises(ValueError):
                desktop._insert_grant(conflict, text)

    def test_manual_price_required_and_cancellation_preserves_previous_draft(self):
        for answers in ([None], ["600", None], ["600", "0"], ["600", ""]):
            with (patch.object(desktop.simpledialog, "askstring", side_effect=answers),
                  patch.object(desktop.messagebox, "showerror"),
                  patch.object(desktop.messagebox, "askyesno") as accept):
                self.assertIsNone(desktop._confirmed_grant(None, "Demo", None))
                accept.assert_not_called()
        with (patch.object(desktop.simpledialog, "askstring", side_effect=["600", "0.001"]),
              patch.object(desktop.messagebox, "askyesno", return_value=True)):
            self.assertIn("600,000 CKB", desktop._confirmed_grant(None, "Demo", None))

    def test_other_drafts_do_not_request_a_grant_quote(self):
        start = Mock()
        with patch.object(desktop.threading, "Thread") as thread:
            desktop.SparkTaskTracker._with_grant(None, None, "Rejection (拒绝通知)", "Demo", start)
            thread.assert_not_called()
        start.assert_called_once_with("")
