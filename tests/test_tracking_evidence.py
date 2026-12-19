"""Local, synthetic post fixtures only."""
from __future__ import annotations

import copy
import unittest

from spark_web.tracking_evidence import extract


def post(number, text, user="owner", created="2026-12-17"):
    return dict(post_number=number, username=user, created_at=created, cooked=text)


def topic(*replies, proposal="Timeline: 3 weeks from approval"):
    return {"id": 314, "url": "https://talk.nervos.org/t/example/314",
            "post_stream": {"posts": [post(1, proposal, created="2026-12-01"), *replies]}}


def evidence(*replies, **options):
    return extract(topic(*replies, **options), [], "In-Progress")


class TrackingEvidenceTests(unittest.TestCase):
    def test_immutable_deterministic_source_coordinates_and_calendar(self):
        source = topic(post(7, "Planned completion date: 5 January 2027."),
                       post(4, "We started work on December 18, 2026.", created="2026-12-17T17:00:00Z"))
        snapshot = copy.deepcopy(source)
        result = extract(source, [], "In-Progress")
        self.assertEqual(result, extract(source, [], "In-Progress"))
        self.assertEqual(source, snapshot)
        start, = result["dates"]["start_date"]
        end, = result["dates"]["planned_completion"]
        self.assertEqual((start["kind"], start["value"], start["post_number"], start["url"]),
                         ("actual_start", "2026-12-18", 4, source["url"] + "/4"))
        self.assertEqual((end["kind"], end["value"]), ("planned_end", "2027-01-05"))
        self.assertIn("5 January", end["summary"])

    def test_only_unquoted_owner_and_committee_can_supply_evidence(self):
        statement = "The project started on 2026-12-03. Project deadline: 2026-12-31."
        source = topic(post(2, statement, "other"),
                       post(3, f"<blockquote>{statement}</blockquote><pre>{statement}</pre>"),
                       post(4, f"<aside>{statement}</aside><code>{statement}</code>"),
                       post(5, "> " + statement), dict(post(6, statement), hidden=True))
        self.assertFalse(any(extract(source, [], "In-Progress")["dates"].values()))
        source["post_stream"]["posts"].append(post(7, statement))
        source["_fetch_incomplete"] = True
        self.assertFalse(any(extract(source, [], "In-Progress")["dates"].values()))
        self.assertFalse(extract(source, [], "In-Progress")["signals"])

    def test_clear_chinese_claims(self):
        result = evidence(post(4, "我们于2026年12月5日正式开工。计划结项日为2027年1月9日。"))
        self.assertEqual([v["value"] for v in result["dates"]["start_date"]], ["2026-12-05"])
        self.assertEqual([v["value"] for v in result["dates"]["planned_completion"]], ["2027-01-09"])

    def test_never_upgrade_promises_estimates_or_negations(self):
        for text in ("We will start work on December 23, 2026.",
                     "We started work on 2026-12-23.", "Work started on 2026-11-30.",
                     "Work started on 2026-12-02 if payment cleared.", "Actual start: 2026-02-31",
                     "计划在2026年12月12日正式开工。", "项目将于2026年12月12日正式启动。",
                     "项目并未于2026-12-10正式开工。", "Work began on 2026-12-05 or 2026-12-06.",
                     "We started work on phase 2 on 2026-12-08.", "项目结项已于2026-12-10通过。",
                     "如果有条件通过，计划结项日期为2027-01-10。",
                     "Work started last month and we shipped a prototype on 2026-12-14.",
                     "We request an extension to 2027-01-10.", "Project deadline is not 2027-01-05.",
                     "The review deadline was extended to 2027-01-07.", "Budget approved on 2026-12-10."):
            with self.subTest(text=text):
                self.assertFalse(any(evidence(post(4, text))["dates"].values()))

    def test_disagreeing_day_or_repeated_dates_remain_signals(self):
        conflict = evidence(post(3, "预计下周二（2026年12月21日）开始本项目，之后从2026年12月28日开始每周同步。"))
        self.assertFalse(any(conflict["dates"].values()))
        claims = {e["kind"]: e for e in conflict["signals"]}
        self.assertTrue(claims["agreed_start"]["conflict"])
        self.assertEqual(claims["first_due"]["value"], "2026-12-28")
        result = evidence(post(3, "Work started on 2026-12-10."), post(4, "实际开工日为2026-12-13。"))
        self.assertFalse(result["dates"]["start_date"])
        self.assertEqual({e["post_number"] for e in result["signals"] if e["conflict"]}, {3, 4})

    def test_extensions_require_explicit_committee_action_and_a_date(self):
        for text in ("We approve the extension to 2027-02-03.", "经讨论决定同意项目延期至2027年2月3日。"):
            with self.subTest(text=text):
                self.assertFalse(evidence(post(4, text))["dates"]["planned_completion"])
                extension, = evidence(post(4, text, "hanssen"))["dates"]["planned_completion"]
                self.assertEqual((extension["kind"], extension["value"]), ("extension", "2027-02-03"))
        for text in ("委员会未批准项目延期至2027年2月3日。", "The extension to 2027-02-03 is not approved."):
            self.assertFalse(evidence(post(4, text, "hanssen"))["dates"]["planned_completion"])

    def test_previous_deadline_suppressed_on_retraction_or_extension_even_without_date(self):
        for text in ("原计划结项日作废。", "委员会批准了本次延期申请。", "Your extension request is approved.",
                     "已确认项目延期至2027-02-01。", "The project deadline has been withdrawn."):
            with self.subTest(text=text):
                result = evidence(post(3, "Project deadline: 2026-12-25."),
                                  post(6, text, "hanssen"))
                self.assertFalse(result["dates"]["planned_completion"])
                self.assertEqual({e["post_number"] for e in result["signals"] if e["conflict"]}, {3, 6})
                self.assertEqual({e["field"] for e in result["signals"]}, {"planned_completion"})

    def test_weekday_time_and_zone_belong_to_original_statement(self):
        for text, day, hour, zone in (
                ("Weekly updates every Saturday by 9pm WAT (UTC+1).", "周六", "21:00", "WAT"),
                ("I propose written updates every Wednesday at 7:30 AM (UTC+7).", "周三", "07:30", "UTC+7"),
                ("每周四，北京时间18:30同步进度。", "周四", "18:30", "北京时间"),
                ("Live call every Friday at 8pm EST. Written updates every Sunday.", "周日", None, None)):
            with self.subTest(text=text):
                result = evidence(post(3, text))
                self.assertFalse(any(result["dates"].values()))
                signal, = result["signals"]
                self.assertEqual((signal["kind"], signal["weekday"], signal.get("time"), signal.get("timezone")),
                                 ("schedule", day, hour, zone))
                self.assertNotIn("confirmed", signal)

    def test_no_year_is_assumed_and_single_changes_are_not_recurring(self):
        result = evidence(post(3, "Project starts on Friday 25 Dec 2026. "
                                  "Weekly updates every Friday, the first one on 1 Jan."),
                          post(4, "The next update will be posted on Monday, 4 January."),
                          post(5, "2027 January 8, First Weekly Report"))
        self.assertFalse(any(result["dates"].values()))
        self.assertEqual([(e["kind"], e["value"]) for e in result["signals"]],
                         [("agreed_start", "2026-12-25"), ("schedule", "周五"),
                          ("first_due", "1 Jan"), ("one_off", "4 January")])
        self.assertTrue(result["signals"][2]["partial"])

    def test_one_off_keeps_its_own_day_and_mismatched_first_due_is_flagged(self):
        weekly, exception = evidence(post(4, "每周二更新，本周改在周四20:00。"))["signals"]
        self.assertEqual((weekly["kind"], weekly["value"]), ("schedule", "周二"))
        self.assertEqual((exception["kind"], exception["value"], exception["time"]), ("one_off", "周四", "20:00"))
        weekly, first = evidence(post(4, "每周二更新，首报 2026年12月24日。"))["signals"]
        self.assertEqual((first["kind"], first["value"], first["conflict"]), ("first_due", "2026-12-24", True))

    def test_budget_demo_and_repository_are_reference_only(self):
        source = topic(post(3, "Total grant: 80 USD", "hanssen"),
                       post(4, '<a href="https://github.com/example/team">Repository</a>'
                               '<p>Beta test:<br>app.example.org</p>'),
                       proposal="Requested budget: $200")
        result = extract(source, [], "In-Progress")
        self.assertFalse(any(result["dates"].values()))
        self.assertEqual([(e["kind"], e["value"]) for e in result["signals"]],
                         [("grant", "$200"), ("grant", "80 USD"),
                          ("repo", "https://github.com/example/team"), ("demo", "app.example.org")])


if __name__ == "__main__":
    unittest.main()
