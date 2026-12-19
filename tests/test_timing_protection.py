"""Regression replays for timeline corrections and previously cached follow-ups."""
from datetime import date
from pathlib import Path
import tempfile
import unittest

from spark_web import committee_agenda, execution_signals as signals
from spark_web.storage import Store


WEEK = "2026-12-16"
NOW = date(2026, 12, 21)


def post(floor, text, day, *, committee=False):
    return dict(post_number=floor, username="xingtianchunyan" if committee else "builder",
                cooked=text, created_at=day)


APPROVAL = post(2, "Your proposal has been conditionally approved.", "2026-12-17", committee=True)


def observe(*posts, **fields):
    project = dict(start_date="2026-12-07", stages=[dict(status="In-Progress", date="2026-12-17")])
    project.update(fields)
    return signals.observe([post(1, "Timeline: 4 weeks from approval", "2026-12-07"), APPROVAL, *posts],
                           "builder", project)


class TimingProtection(unittest.TestCase):
    def test_correcting_approval_never_promotes_a_legacy_start_to_an_agreement(self):
        for stages in ([], [dict(status="In-Progress", date="2026-12-07")],
                       [dict(status="In-Progress", date="2026-12-17")]):
            with self.subTest(stages=stages):
                source = observe(stages=stages, update_schedule=[{"weekday": "周一"}])
                self.assertTrue(source["events"][1].get("approval"))
                self.assertNotIn("start_date", source["tracking"])
                row = signals.evaluate(source, signals.defaults(), now=NOW)
                self.assertNotIn("start_date", row)
                self.assertNotIn("due_date", row)
                self.assertIn("缺少", row["warning"])
                self.assertFalse(row["needs_reply"])

    def test_explicit_dates_keep_precedence_over_actual_first_transfer(self):
        source = observe(post(3, "首款已于2026-12-18发放。", "2026-12-19", committee=True))
        # Exercise a persisted observation from before the change.
        source["tracking"]["start_date"] = "2026-12-07"
        policy = signals.defaults()
        paid = signals.evaluate(source, policy, now=NOW)
        self.assertEqual(paid["start_date"], "2026-12-18")
        self.assertEqual(paid["start_basis"], "首款实际发放日期")
        self.assertFalse(paid["needs_reply"])
        policy["first_payment_date"] = "2026-12-19"
        self.assertEqual(signals.evaluate(source, policy, now=NOW)["start_date"], "2026-12-19")
        source["tracking"]["agreed_start"] = "2026-12-21"
        self.assertEqual(signals.evaluate(source, policy, now=NOW)["start_date"], "2026-12-21")
        policy.update(agreed_start="2026-12-22", first_due_date="2026-12-25")
        manual = signals.evaluate(source, policy, now=NOW)
        self.assertEqual(manual["start_date"], "2026-12-22")
        self.assertEqual(manual["due_date"], "2026-12-25")
        self.assertEqual(signals.evaluate(source, policy, now=date(2027, 1, 1))["reminder_level"], "first")

    def test_first_payment_requires_its_own_confirmed_transfer_date(self):
        for text in ("首款审批中。第二期已于2026-12-01发放。",
                     "首款已于2026-12-01发放？",
                     "The first installment was approved. The second was paid on 2026-12-01.",
                     "If the first installment was paid on 2026-12-01, please confirm.",
                     "The first installment was paid, please update us on 2026-12-01.",
                     "The first installment was paid on 2027-01-01."):
            with self.subTest(text=text):
                source = observe(post(3, text, "2026-12-19", committee=True))
                row = signals.evaluate(source, signals.defaults(), now=NOW)
                self.assertNotIn("start_date", row)
                self.assertFalse(row["reminder_level"])
        notice = ("The first installment (40%, 10,000 CKB) has been disbursed on 2026-12-18. "
                  "The next installment will be reviewed on 2026-12-25.")
        source = observe(post(3, notice, "2026-12-19", committee=True))
        self.assertEqual(signals.evaluate(source, signals.defaults(), now=NOW)["start_date"], "2026-12-18")

    def test_legacy_or_conflicting_payment_evidence_does_not_start_a_clock(self):
        paid = post(3, "首款已于2026-12-18发放。", "2026-12-19", committee=True)
        cached = observe(paid)
        cached["events"][-1].pop("explicit_transfer_date", None)
        earlier = observe(post(3, "首款已于2026-12-01发放。", "2026-12-19", committee=True))
        conflicting = observe(paid, post(4, "首款已于2026-12-19发放。", "2026-12-20", committee=True))
        for source in (cached, earlier, conflicting):
            row = signals.evaluate(source, signals.defaults(), now=date(2027, 1, 20))
            self.assertFalse(row["reminder_level"])
            self.assertNotIn("due_date", row)
            self.assertIn("缺少", row["warning"])

    def test_requests_survive_without_a_clock_and_reviews_do_not_restart_it(self):
        request = post(3, "Please review M2 and release the next installment.", "2026-12-18")
        source = observe(request)
        row = signals.evaluate(source, signals.defaults(), now=NOW)
        self.assertTrue(row["payment_requested"])
        self.assertTrue(row["needs_reply"])
        self.assertEqual(row["scene"], "milestone")
        self.assertFalse(row["reminder_level"])
        for text in ("The committee approved the milestone for this proposal.",
                     "The committee has completed its review. The deliverables did not pass.",
                     "We approved project completion.", "委员会同意拨款。"):
            with self.subTest(text=text):
                event = observe(request, post(4, text, "2026-12-19", committee=True))["events"][-1]
                self.assertFalse(event.get("approval"))

    def test_current_agenda_rechecks_saved_source_without_rewriting_history(self):
        topic = "11446"
        stale = dict(recommendation="提醒更新", reminder_level="first", due_date="2026-12-14")
        cached = dict(post_id=topic, execution=stale, overdue_7d=True)
        agenda = committee_agenda.Agenda(WEEK, {"items": {"in_progress": [cached]}}, {}, [], {})
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / "test.db").transaction() as conn:
            def card():
                return agenda.project(conn, {}, {}, meetings=[])["items"]["in_progress"][0]

            self.assertTrue(card()["overdue_7d"])  # No observation yet, keep the cached marker.
            source = dict(observe(), week=WEEK, observed=str(NOW))
            source["tracking"]["start_date"] = "2026-12-07"
            signals._save(conn, "execution_history:" + topic, source)
            signals._save(conn, f"execution_snapshot:{topic}:{WEEK}", stale)
            signals._save(conn, f"execution_snapshot:{topic}:2026-12-09", stale)
            changes = conn.total_changes
            for _ in range(2):
                current = card()
                self.assertIn("缺少", current["execution"]["warning"])
                self.assertFalse(current["overdue_7d"])
            self.assertEqual(signals.describe(conn, topic, "2026-12-09"), stale)
            self.assertEqual(conn.total_changes, changes)
            self.assertTrue(cached["overdue_7d"])
            agenda.live[topic]["overdue_7d"] = False
            signals.save_settings(conn, dict(agreed_start="2026-12-07"), topic)
            self.assertTrue(card()["overdue_7d"])
