"""Offline tests for the two Tk approval drafting entry points."""
import time
import unittest
from unittest.mock import Mock, patch

import spark_task_tracker as desktop
from spark_web import grant_quote


class DesktopGrantTests(unittest.TestCase):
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
