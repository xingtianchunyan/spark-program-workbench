"""Isolated, shortened examples of report attribution and deadline calculation."""
from datetime import date
from copy import deepcopy
import unittest

from spark_web import execution_signals as signals


def post(n, at, body):
    return dict(post_number=n, username="builder", created_at=at, cooked=body)


def evaluate(posts=(), *, now="2026-12-19", start="2026-12-19", due="", **tracking):
    source = signals.observe(posts, "builder", tracking)
    policy = dict(signals.defaults(), agreed_start=start, first_due_date=due)
    return signals.evaluate(source, policy, now=date.fromisoformat(now))


class ReportPeriods(unittest.TestCase):
    def test_seven_historical_windows(self):
        for posts, start, due, now, expected in [
            ([post(4, "2026-12-17", "Work starts Monday. I'll post my first weekly update on 28 Dec.")],
             "2026-12-21", "2026-12-28", "2026-12-19", "2026-12-28"),
            ([post(6, "2026-12-18T17:05Z", "I received the first installment. I will post the first "
                                        "weekly progress update next Thursday.")],
             "2026-12-19", "2026-12-24", "2026-12-19", "2026-12-24"),
            ([post(8, "2026-12-18T13:14Z", "Week 1 progress update (December 18, 2026)\nImplemented the UI."),
              post(10, "2026-12-19", "The first installment has been received. I posted the Week 1 "
                                     "progress update above and will work on Week 2.")],
             "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-25"),
            ([post(19, "2026-12-15", "以下是本周进度更新，Testnet 合约已部署。")],
             "2026-12-10", "2026-12-15", "2026-12-19", "2026-12-22"),
            ([post(14, "2026-12-19", "Confirming receipt. My first weekly update will be posted on Saturday.")],
             "2026-12-19", "2026-12-20", "2026-12-19", "2026-12-20"),
            ([post(17, "2026-11-15T19:10Z", "Week 2 Progress Report\nReporting period: Week 2 (9–15 November 2026)")],
             "2026-11-09", "2026-11-15", "2026-11-16", "2026-11-22"),
            ([post(11, "2026-09-29T16:53Z", "2026 September 29, First Weekly Report\nThe order has been placed.")],
             "2026-09-22", "2026-09-29", "2026-09-30", "2026-10-06")]:
            with self.subTest(posts=posts):
                row = evaluate(posts, start=start, due=due, now=now)
                self.assertEqual(row["due_date"], expected)
                self.assertFalse(row["reminder_level"])

    def test_non_reports_do_not_advance_the_clock(self):
        for body in ("收款已确认，下周二发周报。", "第一期周报已在上面提交。", "本周暂无进展。",
                     "I already posted this week's progress report above.",
                     "I look forward to sharing my first weekly update.", "The payment is fixed at 10 CKB.",
                     "Weekly update: I will post the report on Friday.", "每周五发布周报。",
                     "Weekly update next Friday.", "I propose a weekly update every Monday.",
                     "Next weekly update: Monday at 21:00 UTC", "As stated in the Week 2 report, tranches are fixed.",
                     "Two updates following my Week 3 report:", "Apologies for the late Week 3 report.",
                     "Thank you for the follow-up. I built a supporting page.",
                     "&gt; Weekly report: shipped a patch.",
                     "Thanks for the review. See my Week 1 update above.",
                     "Here is the requested additional evidence. I added the video link.",
                     "补充材料：已提交上周要求的测试结果。", "Please review the completed deliverables.",
                     "请评审已完成的交付物。", "I have not finished the weekly update yet.",
                     "<aside>Weekly update. Implemented the UI.</aside>Thanks!"):
            with self.subTest(body=body):
                row = evaluate([post(2, "2026-12-19", body)], due="2026-12-24")
                self.assertEqual(row["due_date"], "2026-12-24")
                self.assertFalse(row["last_update"])

    def test_distinct_report_and_request_can_coexist(self):
        for text in ("I confirm receipt. Weekly update: Implemented the UI. Please review M2 and release 40%.",
                     "已收到首款。本周进展：已上线新版。请评审并拨款。"):
            row = evaluate([post(2, "2026-12-19", text)], due="2026-12-19")
            self.assertEqual(row["due_date"], "2026-12-26")
            self.assertEqual(row["scene"], "milestone")
            self.assertTrue(row["payment_requested"])
            self.assertFalse(row["reminder_level"])

    def test_late_catchup_and_repeated_posts_cover_one_period_only(self):
        for text in ("周报（2026年12月04日）", "Weekly update for 2026-12-04",
                     "Weekly report\nReporting period: November 28 – December 4, 2026"):
            with self.subTest(text=text):
                row = evaluate([post(2, "2026-12-04", "Weekly update: shipped a patch."),
                                post(3, "2026-12-18", text)], start="2026-12-01", due="2026-12-04")
                self.assertEqual(row["due_date"], "2026-12-11")
                self.assertEqual(row["reminder_level"], "gentle")

    def test_conflicting_period_pauses_reminder_without_hiding_a_request(self):
        body = "Weekly update\nReporting period: 2026-12-01 to 2026-12-06\nReporting period: 2026-12-13"
        row = evaluate([post(3, "2026-12-15", body)], start="2026-12-01", due="2026-12-06")
        self.assertTrue(row["warning"])
        self.assertFalse(row["reminder_level"])
        row = evaluate([post(3, "2026-12-15", body+"\nPlease review M2.")], start="2026-12-01")
        self.assertEqual(row["scene"], "milestone")

    def test_confirmed_local_zone_and_manual_preconverted_weekday(self):
        slot = dict(weekday="周六", time="22:00", timezone="UTC+1", confirmed=True)
        kwargs = dict(start="2026-12-17", update_schedule=[slot])
        row = evaluate(**kwargs)
        self.assertEqual(row["due_date"], "2026-12-20")
        self.assertTrue(row["due_at"].startswith("2026-12-20T05:00"))
        row = evaluate([post(3, "2026-12-19T20:00Z", "Weekly report for 2026-12-19")],
                       now="2026-12-20", **kwargs)
        self.assertEqual(row["due_date"], "2026-12-27")
        row = evaluate(manual_update_weekdays={"0": "周日"}, **kwargs)
        self.assertEqual(row["due_date"], "2026-12-20")
        self.assertNotIn("due_at", row)
        self.assertEqual(slot["weekday"], "周六")

    def test_confirmed_clock_applies_to_grace_and_encouragement(self):
        slot = dict(weekday="周一", time="22:00", timezone="UTC+1", confirmed=True)
        policy = dict(signals.defaults(), agreed_start="2026-12-17", encourage_cycles=1)
        source = signals.observe([], "builder", dict(update_schedule=[slot]))
        for stamp, level in [("2026-12-29T04:59:59+08:00", ""), ("2026-12-29T05:00:00+08:00", "first")]:
            row = signals.evaluate(dict(source, observed_at=stamp), policy, now=date(2026, 12, 29))
            self.assertEqual(row["due_at"], "2026-12-22T05:00+08:00")
            self.assertEqual(row["reminder_level"], level)
        slot = dict(weekday="周五", time="20:00", timezone="UTC+7", confirmed=True)
        for when, encourage in [("2026-12-18T12:59Z", True), ("2026-12-18T13:01Z", False)]:
            source = signals.observe([post(3, when, "Weekly update")], "builder", dict(update_schedule=[slot]))
            row = signals.evaluate(source, policy, now=date(2026, 12, 19))
            self.assertEqual(row["due_at"], "2026-12-25T21:00+08:00")
            self.assertEqual(row["recommendation"] == "肯定与鼓励", encourage)

    def test_unconfirmed_timezone_missing_clock_and_invalid_zone_are_not_assumed(self):
        for slot in (dict(weekday="周五", text="每周五下午", confirmed=False),
                     dict(weekday="周五", time="20:00", timezone="UTC+7"),
                     dict(weekday="周五", timezone="UTC+7", confirmed=True),
                     dict(weekday="周五", timezone="UTC+37", time="20:00", confirmed=True)):
            row = evaluate(start="2026-10-01", update_schedule=[slot])
            self.assertTrue(row["warning"])
            self.assertFalse(row["reminder_level"])

    def test_legacy_event_cannot_promote_a_promise_or_trigger_a_reminder(self):
        event = dict(floor=3, date="2026-12-19", progress=True, summary="I will post a weekly update.",
                     applicant=True, flags=[])
        source = dict(events=[event], tracking={"agreed_start": "2026-12-17"})
        before = deepcopy(source)
        row = signals.evaluate(source, signals.defaults(), now=date(2027, 1, 17))
        self.assertTrue(row["warning"])
        self.assertFalse(row["reminder_level"])
        self.assertNotIn("due_date", row)
        self.assertEqual(before, source)
