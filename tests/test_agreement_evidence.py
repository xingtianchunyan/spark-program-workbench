"""Agreement evidence must stay attributable, tentative and source-local."""
from __future__ import annotations

import unittest

from spark_web.tracking_evidence import extract


def updates(*texts):
    posts = [dict(post_number=number, username="owner", created_at="2026-12-01", cooked=text)
             for number, text in enumerate(["Project proposal", *texts], 1)]
    topic = dict(id=42, post_stream={"posts": posts})
    result = extract(topic, [], "In-Progress")
    return [s for s in result["signals"] if s["kind"] in {"schedule", "first_due", "one_off"}]


class AgreementEvidence(unittest.TestCase):
    def test_source_clock_and_deadline_type(self):
        for text, clock, zone, timing in (
            ("Progress reports every Tuesday by 10pm WAT (UTC+1).", "22:00", "WAT", "by"),
            ("每周二北京时间晚上8点半前更新。", "20:30", "北京时间", "by"),
            ("每周二下午6点左右提交周报。", "18:00", None, "around"),
            ("Written updates every Tuesday at 10:00 pm Lagos time (21:00 UTC).", "22:00", "Africa/Lagos", "at"),
            ("Written updates every Tuesday around 13:00 Beijing time.", "13:00", "北京时间", "around"),
            ("We publish updates on Tuesdays at 12:05 am GMT−04:00.", "00:05", "GMT-04:00", "at"),
            ("每周二，按 UTC+05:30 更新。", None, "UTC+05:30", "day"),
            ("每周二更新。", None, None, "day"),
        ):
            with self.subTest(text=text):
                row, = updates(text)
                self.assertEqual((row["weekday"], row.get("time"), row.get("timezone"), row["timing"]),
                                 ("周二", clock, zone, timing))
                self.assertFalse(row.get("conflict"))
                self.assertNotIn("confirmed", row)

    def test_proposal_or_followup_question_is_not_confirmation(self):
        for text in ("I suggest posting progress updates every Friday by 8pm UTC + 7.",
                     "每周五更新，能否接受？", "I can post updates every Friday. Does that work for you?"):
            with self.subTest(text=text):
                row, = updates(text)
                self.assertTrue(row["conditional"])
                self.assertEqual(row["post_number"], 2)
                self.assertTrue(row["url"].endswith("/42/2"))

    def test_calls_stay_separate_from_written_reports(self):
        for text in ("Weekly update call every Thursday at 9:00 UTC and written updates every Sunday.",
                     "每周四上午9点线上同步会议，每周日文字更新。",
                     "Weekly progress update meetings every Thursday at 9 am UTC. I post every Sunday."):
            with self.subTest(text=text):
                row, = updates(text)
                self.assertEqual((row["weekday"], row["timing"]), ("周日", "day"))
                self.assertNotIn("time", row)
                self.assertNotIn("timezone", row)

    def test_report_titles_and_past_submissions_are_not_promises(self):
        self.assertFalse(updates("Weekly update meeting every Thursday. First one on 12 December.",
                                 "I submitted my first weekly report on Monday, December 7, 2026.",
                                 "First weekly report — Tuesday, December 8, 2026.",
                                 "本周进展更新（2026-12-09 周三）",
                                 "2026-12-09 Weekly progress report Wednesday",
                                 "<blockquote>Weekly updates every Saturday by 10pm.</blockquote>"))

    def test_invalid_or_competing_source_data_is_flagged(self):
        for text in ("Weekly updates every Friday at 24:40 UTC.",
                     "Weekly updates every Friday at 13pm WAT.",
                     "Weekly reports every Friday or Sunday.",
                     "每周一、三、五提交周报。",
                     "每周五北京时间20:00更新（13:00 UTC）。",
                     "Weekly reports every Friday by 21:00 WAT (UTC+2).",
                     "每周五更新的约定取消。", "I no longer post updates every Friday.",
                     "首报日期为2027年2月29日。"):
            with self.subTest(text=text):
                row, = updates(text)
                self.assertTrue(row["conflict"])
                self.assertNotIn("confirmed", row)

    def test_first_date_and_exception_never_change_recurrence(self):
        weekly, first, special = updates("每周三早上9点更新，首报 2026年12月23日。",
                                         "The next update will be on Friday by 7pm WAT.")
        self.assertEqual((weekly["kind"], weekly["weekday"], weekly["time"]), ("schedule", "周三", "09:00"))
        self.assertEqual((first["kind"], first["value"], first["partial"]), ("first_due", "2026-12-23", False))
        self.assertEqual((special["kind"], special["weekday"], special["time"], special["timezone"]),
                         ("one_off", "周五", "19:00", "WAT"))
        self.assertNotIn("timezone", weekly)
        self.assertNotIn("time", first)

    def test_partial_date_is_literal_even_across_a_year_boundary(self):
        for expression in ("Jan. 5", "5 January", "1月5日", "1/5"):
            with self.subTest(expression=expression):
                row, = updates("My first weekly update is due on Tuesday (" + expression + ").")
                self.assertEqual((row["kind"], row["value"], row["partial"]), ("first_due", expression, True))

    def test_starting_date_explicitly_tied_to_updates(self):
        for text in ("每周二提交周报，从2026年12月22日开始。", "Updates every Tuesday starting on December 22, 2026."):
            with self.subTest(text=text):
                weekly, first = updates(text)
                self.assertEqual((weekly["kind"], first["kind"], first["value"]),
                                 ("schedule", "first_due", "2026-12-22"))

    def test_close_but_distinct_commitments_keep_their_own_times(self):
        one, two = updates("We will send weekly reports every Friday at 17:00 UTC.",
                           "I propose weekly reports every Friday at 18:00 UTC.")
        self.assertEqual([(e["post_number"], e["time"]) for e in (one, two)], [(2, "17:00"), (3, "18:00")])
        self.assertNotIn("conditional", one)
        self.assertTrue(two["conditional"])

    def test_first_before_recurring_is_not_merged(self):
        weekly, first = updates("First report due Thursday December 24th, 2026 by 10pm WAT, "
                                "then every Friday at 07:00 UTC.")
        self.assertEqual((weekly["weekday"], weekly["time"], weekly["timezone"], weekly["timing"]),
                         ("周五", "07:00", "UTC", "at"))
        self.assertEqual((first["value"], first["time"], first["timezone"], first["timing"]),
                         ("2026-12-24", "22:00", "WAT", "by"))

    def test_local_exception_in_adjacent_clause(self):
        weekly, switch = updates("每周三早上 9 点更新；本周改为周四 20:00。")
        self.assertEqual((weekly["weekday"], weekly["time"]), ("周三", "09:00"))
        self.assertEqual((switch["kind"], switch["weekday"], switch["time"]), ("one_off", "周四", "20:00"))


if __name__ == "__main__":
    unittest.main()
