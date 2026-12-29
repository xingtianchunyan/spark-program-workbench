import unittest

from tools.trace_committee import reasons


class Diagnostics(unittest.TestCase):
    def check(self, groups=(), status="open", complete=True, observed="w"):
        return reasons({"complete": complete, "stale": False},
                       {"matters": {"payment": status}}, set(groups), observed, "w")

    def test_review_alone_is_not_a_payment_action(self):
        self.assertIn("open_without_current_action", self.check(["review"]))

    def test_closed_and_missing_material_are_distinct(self):
        self.assertEqual(self.check(status="handled", complete=False), ["incomplete_source"])

    def test_followup_and_waiting_are_distinct(self):
        self.assertEqual(self.check(["followup"]), [])
        self.assertIn("open_but_waiting", self.check(["waiting"]))

    def test_stale_week_flag_stays_with_topic(self):
        self.assertEqual(self.check(["vote"], observed="old"), ["different_week"])
