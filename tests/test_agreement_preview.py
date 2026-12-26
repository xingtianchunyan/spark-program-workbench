"""A committee preview never edits a setting, creates a reminder or reads a database."""
from copy import deepcopy
from datetime import date
from unittest import TestCase

from spark_web import execution_signals as signals
from spark_web.agreement_preview import beijing_time, simulate


RULE = dict(weekday="周六", time="22:00", timezone="UTC+01:00", timing="by", first_due="2026-12-19")
BEIJING = dict(weekday="周二", timezone="Asia/Shanghai", timing="day", first_due="2026-12-15")


def snapshot(*posts, observed="2026-12-21", **tracking):
    source = signals.observe([
        dict(post_number=i, username="builder", created_at=stamp, cooked=text)
        for i, (stamp, text) in enumerate(posts, 2)
    ], "builder", tracking)
    return {**source, "observed": observed}


class AgreementPreview(TestCase):
    def test_local_first_report_and_beijing_grace_without_start_date(self):
        source = snapshot(("2026-12-19T20:00Z", "Weekly report for 2026-12-19. Shipped."),
                          ("2026-12-20T19:00Z", "I already posted my weekly report above."))
        policy = dict(first_days=3, late_days=7)
        before = deepcopy((source, policy, RULE))
        self.assertEqual(simulate(RULE, source, policy), dict(
            last_update="2026-12-20", period="2026-12-19", as_of="2026-12-21",
            due="2026-12-27 05:00", grace_days=7, remind_at="2027-01-03 05:00", note="",
        ))
        self.assertEqual(before, (source, policy, RULE))
        self.assertEqual(beijing_time(RULE, date(2026, 12, 20)), "每周日 05:00 前")
        self.assertEqual(beijing_time(dict(RULE, weekday=""), date(2026, 12, 20)), "2026-12-20 05:00 前")
        self.assertEqual(beijing_time(BEIJING, date(2026, 12, 20)), "每周二")

    def test_commitment_and_transfer_confirmation_do_not_credit_first_cycle(self):
        source = snapshot(("2026-12-19T10:10Z", "I received the first payment. I will post a weekly report."))
        result = simulate(RULE, source, dict(first_days=3, late_days=9))
        self.assertEqual(result["due"], "2026-12-20 05:00")
        self.assertEqual(result["remind_at"], "2026-12-23 05:00")
        self.assertEqual(result["grace_days"], 3)
        self.assertFalse(result["last_update"])

    def test_existing_reminder_suppresses_only_the_same_pending_period(self):
        source = snapshot(observed="2026-12-23")
        reminder = dict(floor=2, decision="提醒更新", date="2026-12-22")
        source["events"].append(reminder)
        row = simulate(BEIJING, source, {})
        self.assertEqual(row["due"], "2026-12-15")
        self.assertEqual(row["grace_days"], 7)
        self.assertIn("不重复", row["note"])
        self.assertEqual(row["remind_at"], "")
        report = snapshot(("2026-12-23", "Weekly report for 2026-12-22"), observed="2026-12-23")
        source["events"].append(dict(report["events"][0], floor=3))
        self.assertEqual(simulate(BEIJING, source, {})["remind_at"], "2027-01-05")

    def test_exceptional_first_date_does_not_move_recurring_weekday(self):
        # A Friday first report and the next Saturday are distinct local dates.
        rule = dict(RULE, first_due="2026-12-18")
        source = snapshot(("2026-12-18T20:30Z", "Weekly report for 2026-12-18"))
        self.assertEqual(simulate(rule, source, {})["due"], "2026-12-20 05:00")
        source = snapshot(("2026-12-19T20:30Z", "Weekly report for 2026-12-19"))
        self.assertEqual(simulate(rule, source, {})["due"], "2026-12-27 05:00")
        self.assertPaused(simulate(dict(rule, weekday=""), source, {}), "后续")

    def test_late_posts_and_catchups_do_not_pay_for_a_future_week(self):
        source = snapshot(("2026-12-15T16:59Z", "Weekly report for 2026-12-15"),
                          ("2026-12-23T08:00Z", "Weekly report for 2026-12-15"), observed="2026-12-23")
        row = simulate(BEIJING, source, dict(late_days=4))
        self.assertEqual(row["due"], "2026-12-22")
        self.assertEqual(row["remind_at"], "2026-12-26")
        self.assertEqual(row["last_update"], "2026-12-16")
        self.assertEqual(row["period"], "2026-12-15")
        late = snapshot(("2026-12-15T16:59Z", "Weekly report: progress."))
        self.assertEqual(simulate(BEIJING, late, {})["due"], "2026-12-22")

    def test_only_explicit_anchors_and_beijing_manual_setting(self):
        rule = dict(RULE, first_due="")
        source = snapshot(start_date="2026-12-19", update_date="2026-12-20")
        self.assertPaused(simulate(rule, source, {}), "开始")
        for policy in (dict(agreed_start="2026-12-19"), dict(first_payment_date="2026-12-19"),
                       dict(first_due_date="2026-12-20")):
            self.assertEqual(simulate(rule, source, policy)["due"], "2026-12-20 05:00")
        self.assertPaused(simulate(RULE, source, dict(first_due_date="2026-12-19")), "不一致")
        self.assertPaused(simulate(RULE, source, dict(agreed_start="2026-12-21")), "早于")

    def test_payment_requires_independent_dated_evidence_after_approval(self):
        rule = dict(BEIJING, first_due="")
        source = snapshot()
        source["events"] = [dict(floor=2, approval=True, date="2026-12-10"),
                            dict(floor=3, date="2026-12-13", first_payment="2026-12-12")]
        self.assertPaused(simulate(rule, source, {}))
        source["events"][1]["explicit_transfer_date"] = True
        self.assertEqual(simulate(rule, source, {})["due"], "2026-12-15")
        source["events"][1]["first_payment"] = "2026-12-09"
        self.assertPaused(simulate(rule, source, {}))

    def test_missing_zone_unconfirmed_approximate_incomplete_or_stale(self):
        source = snapshot(("2026-12-15", "Weekly report for 2026-12-15"))
        for values, note in (({}, "确认"), (dict(BEIJING, timezone=""), "时区"),
                             (dict(BEIJING, timezone="UTC-07:00"), "时刻"),
                             (dict(RULE, timing="around"), "约略")):
            row = simulate(values, source, {})
            self.assertEqual(row["last_update"], "2026-12-15")
            self.assertPaused(row, note)
        self.assertEqual(beijing_time(dict(RULE, timezone=""), date(2026, 12, 21)), "")
        self.assertEqual(beijing_time(dict(BEIJING, timezone="UTC"), date(2026, 12, 21)), "")
        self.assertEqual(beijing_time(dict(RULE, timing="around"), date(2026, 12, 21)), "每周日 约 05:00")
        self.assertPaused(simulate(BEIJING, {}, {}))
        self.assertPaused(simulate(BEIJING, dict(source, incomplete=True), {}))
        row = simulate(BEIJING, source, {}, warning="sensitive raw warning")
        self.assertPaused(row)
        self.assertNotIn("sensitive", str(row))
        self.assertEqual(row["last_update"], "2026-12-15")
        source["events"][0].pop("report_kind")
        self.assertPaused(simulate(BEIJING, source, {}))

    def test_reapproval_resets_reports_and_snapshot_history_must_not_include_future_events(self):
        source = snapshot(("2026-12-11", "Implemented a feature."),
                          ("2026-12-13", "Weekly report for 2026-12-13"))
        source["events"].append(dict(floor=4, approval=True, date="2026-12-14"))
        row = simulate(BEIJING, source, {})
        self.assertEqual(row["due"], "2026-12-15")
        self.assertFalse(row["last_update"])
        self.assertFalse(simulate({}, source, {})["last_update"])
        self.assertPaused(simulate(dict(BEIJING, first_due="2026-12-13"), source, {}), "立项")
        source["events"][-1]["date"] = "2026-12-22"
        self.assertPaused(simulate(BEIJING, source, {}))
        source = snapshot(("2026-12-21T05:00Z", "Weekly report"))
        source["observed_at"] = "2026-12-21T04:50Z"
        row = simulate(BEIJING, source, {})
        self.assertPaused(row)
        self.assertFalse(row["last_update"])
        source["observed_at"] = "2026-12-22T04:50Z"
        self.assertPaused(simulate(BEIJING, source, {}))

    def test_malformed_or_conflicting_report_and_pending_decision(self):
        source = snapshot(("2026-12-15", "Weekly report for 2026-12-15"),
                          ("2026-12-17", "Please review M2 and release 40%."))
        row = simulate(BEIJING, source, {})
        self.assertPaused(row, "评审")
        self.assertEqual(row["last_update"], "2026-12-15")
        source["events"].append(dict(floor=4, date="2026-12-18", decision="待补充说明"))
        self.assertPaused(simulate(BEIJING, source, {}), "补充")
        source["events"].append(dict(floor=5, date="2026-12-19", decision="通过评审"))
        # The milestone decision alone leaves the payment request pending.
        self.assertPaused(simulate(BEIJING, source, {}))
        source["events"].append(dict(floor=6, date="2026-12-20", decision="同意拨款"))
        self.assertEqual(simulate(BEIJING, source, {})["due"], "2026-12-22")
        source["events"].append(dict(floor=7, date="2026-12-21", decision="通过并结项"))
        self.assertPaused(simulate(BEIJING, source, {}), "结项")
        for data in (dict(period_conflict=True), dict(period_end="bad"), dict(date="2026-12-23")):
            report = dict(source["events"][0], **data)
            self.assertPaused(simulate(BEIJING, dict(source, events=[report]), {}))

    def test_dst_recurrence_is_rebuilt_from_the_local_calendar(self):
        rule = dict(weekday="周五", time="11:30", timezone="America/New_York",
                    timing="at", first_due="2027-03-12")
        self.assertEqual(beijing_time(rule, date(2027, 3, 13)), "每周六 00:30")
        self.assertEqual(beijing_time(rule, date(2027, 3, 14)), "每周五 23:30")
        self.assertEqual(simulate(rule, snapshot(observed="2027-03-12"), {})["due"], "2027-03-13 00:30")
        source = snapshot(("2027-03-12T16:30Z", "Weekly report for 2027-03-12"), observed="2027-03-13")
        self.assertEqual(simulate(rule, source, {})["due"], "2027-03-19 23:30")
        for first, clock in (("2027-03-14", "02:30"), ("2027-11-07", "01:30")):
            ambiguous = dict(rule, weekday="周日", first_due=first, time=clock)
            self.assertPaused(simulate(ambiguous, snapshot(), {}), "夏令")

    def assertPaused(self, row, note=""):
        self.assertTrue(row["note"])
        self.assertIn(note, row["note"])
        self.assertIsNone(row["grace_days"])
        for key in ("due", "remind_at"):
            self.assertEqual(row[key], "")
