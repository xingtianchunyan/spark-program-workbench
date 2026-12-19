"""Regression checks use only temporary JSON and local post fixtures."""
from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from spark_web import project_tracking as tracking, tracking_review


APPROVED = "The committee has approved your proposal."
CONDITIONAL = ("Your proposal has been conditionally approved. You may request the "
               "remaining 80% as work progresses or at completion.")
FINISHED = "The committee has approved the project's completion."
DATES = ("start_date", "planned_completion", "actual_completion")


def post(number, text, day="2026-12-17", author="hanssen"):
    return dict(post_number=number, created_at=day, username=author, cooked=f"<p>{text}</p>")


def board(bucket):
    item = dict(id=11446, title="ckb-cycle-tools", url="https://talk.nervos.org/t/11446",
                created_at="2026-12-07", last_posted_at="2026-12-23")
    return {"classified": {bucket: [item]}, "board_whitelist": {}}


class TrackingDates(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = patch.object(tracking, "PROJECT_TRACKING_PATH", Path(folder.name) / "tracking.json")
        path.start()
        self.addCleanup(path.stop)

    def refresh(self, *posts, bucket="in_progress", proposal="Timeline: 4 weeks from approval",
                incomplete=False, **options):
        first = post(1, proposal, "2026-12-07", "applicant")
        topic = {"id": 11446, "post_stream": {"posts": [first, *posts]}, "_fetch_incomplete": incomplete}
        options.setdefault("scope", "all")
        result = tracking.refresh_from_forum(board(bucket), lambda _: topic, **options)
        self.assertEqual(len(result["refresh_errors"]), int(incomplete), result["refresh_errors"])
        return result["projects"][0]

    def test_december_approval_does_not_start_project_or_close_it(self):
        row = self.refresh(post(3, CONDITIONAL), post(4, "Work starts on Monday 21 Dec 2026. "
                           "First weekly update on 28 Dec.", author="applicant"), scope="active")
        self.assertEqual([(e["status"], e["date"]) for e in row["stages"]],
                         [("Submitted", "2026-12-07"), ("In-Progress", "2026-12-17")])
        self.assertTrue(row["stages"][1]["conditional"])
        self.assertFalse(any(row.get(k) for k in DATES))
        self.assertFalse(row.get("planned_estimate"))

    def test_only_tag_carries_no_decision_date(self):
        for bucket in ("in_progress", "completion", "pending", "closure"):
            with self.subTest(bucket=bucket):
                row = self.refresh(post(2, "The committee has completed its review. "
                                           "The final deliverables do not meet the acceptance criteria."),
                                   bucket=bucket, topic_ids={"11446"})
                self.assertFalse(any(row.get(k) for k in DATES))
                self.assertFalse(row.get("planned_estimate"))
                self.assertFalse(row["stages"][-1]["post_number"])
                self.assertFalse(row["stages"][-1]["date"])
                self.assertFalse(row["pending_rounds"])

    def test_explicit_approval_anchor_is_display_only_and_calendar_aware(self):
        for duration, expected in [("4 weeks", "2027-02-28"), ("1 month", "2027-02-28"),
                                   ("2 months", "2027-03-31")]:
            with self.subTest(duration=duration):
                row = self.refresh(post(3, APPROVED, "2027-01-31"),
                                   proposal=f"<strong>Timeline:</strong> {duration} from approval")
                self.assertFalse(any(row.get(k) for k in DATES))
                estimate = row["planned_estimate"]
                self.assertEqual((estimate["value"], estimate["anchor"], estimate["post_number"]),
                                 (expected, "2027-01-31", 3))
        row = self.refresh(post(3, APPROVED), proposal="工期：自立项之日起 4 周")
        self.assertEqual(row["planned_estimate"]["value"], "2027-01-14")

    def test_unreadable_or_ambiguous_cache_is_never_replaced(self):
        for raw in ('{"projects":[', '{}', '{"projects":{}}', '{"projects":[{}]}',
                    '{"projects":[{"topic_id":"11446"},{"topic_id":11446}]}'):
            with self.subTest(raw=raw):
                path = tracking.PROJECT_TRACKING_PATH
                path.write_text(raw, encoding="utf-8")
                with patch.object(tracking, "save") as save:
                    with self.assertRaisesRegex(ValueError, "项目跟踪"):
                        tracking.refresh_from_forum(board("in_progress"), lambda _: {})
                    with self.assertRaisesRegex(ValueError, "项目跟踪"):
                        tracking.import_text("名称,开始日期\nckb-cycle-tools,2026-12-17", board("in_progress"))
                    save.assert_not_called()
                self.assertEqual(path.read_text(encoding="utf-8"), raw)

    def test_no_completion_on_inline_negation_or_retracted_notice(self):
        for replies in ([post(3, "The project has <code>not</code> been completed.")],
                        [post(3, "该项目已结项。更正：该项目尚未结项。")],
                        [post(3, FINISHED), post(5, "Correction: this project has not been completed.")]):
            with self.subTest(replies=replies):
                row = self.refresh(*replies, bucket="completion")
                self.assertFalse(row.get("actual_completion"))

    def test_mismatched_topic_cannot_update_an_existing_project(self):
        old = dict(topic_id="11446", notes="保留", start_date="2026-12-07")
        tracking.save({"projects": [old], "funding_synced_at": "preserved"})
        wrong = dict(id=12345, post_stream={"posts": [post(1, "Other", "2026-11-01"), post(4, FINISHED)]})
        result = tracking.refresh_from_forum(board("completion"), lambda _: wrong, scope="all")
        self.assertEqual(result["projects"], [dict(old, evidence_complete=False)])
        self.assertEqual(len(result["refresh_errors"]), 1)
        self.assertEqual(result["funding_synced_at"], "preserved")

    def test_ambiguous_name_is_not_enough_to_attach_dates(self):
        data = board("in_progress")
        data["classified"]["in_progress"].append({"id": 11447, "title": "Spark Program | ckb-cycle-tools"})
        value = tracking.import_text("名称,开始日期\nckb-cycle-tools,2026-12-22", data)
        self.assertFalse(any(row.get("start_date") for row in value["projects"]))

    def test_empty_fetch_keeps_existing_stage_history(self):
        old = self.refresh(post(3, APPROVED))
        result = tracking.refresh_from_forum(board("in_progress"), lambda _: {"post_stream": {"posts": []}})
        self.assertEqual(result["projects"], [dict(old, evidence_complete=False)])
        self.assertEqual(len(result["refresh_errors"]), 1)

    def test_ambiguity_withdraws_estimate_never_sets_a_deadline(self):
        self.refresh(post(3, APPROVED))
        for proposal in ("Duration: 4 weeks", "Timeline: 4 weeks from start",
                         "Duration: 2 months from approval or first payment",
                         "Timeline: 5 weeks from approval\nTimeline: 4 weeks from approval",
                         "Timeline: 0 months from approval", "Timeline: 999999 months from approval",
                         "<blockquote>Timeline: 4 weeks from approval</blockquote>"):
            with self.subTest(proposal=proposal):
                row = self.refresh(post(3, APPROVED), proposal=proposal)
                self.assertFalse(row.get("planned_estimate"))
                self.assertFalse(row.get("planned_completion"))
        self.assertFalse(self.refresh(post(3, APPROVED), post(4, APPROVED)).get("planned_estimate"))
        self.assertFalse(self.refresh(post(3, APPROVED), incomplete=True).get("planned_estimate"))

    def test_completion_needs_matching_status_unambiguous_reply_and_complete_fetch(self):
        for bucket, replies, partial in (
            ("closure", [post(3, "The committee has decided to close the project.")], False),
            ("in_progress", [post(3, FINISHED)], False),
            ("completion", [post(3, FINISHED)], True),
            ("completion", [post(3, FINISHED, author="applicant")], False),
            ("completion", [post(3, FINISHED, day="2026-02-30")], False),
            ("completion", [post(3, FINISHED, day="2026-11-30")], False),
            ("completion", [post(3, FINISHED), post(4, APPROVED)], False),
            ("completion", [post(3, FINISHED), post(4, FINISHED)], False),
            ("completion", [post(3, "The committee has decided to close the project."), post(4, FINISHED)], False),
        ):
            with self.subTest(bucket=bucket, replies=replies, partial=partial):
                row = self.refresh(*replies, bucket=bucket, incomplete=partial)
                self.assertFalse(row.get("actual_completion"))
                review = tracking_review.preview({"projects": [row]})["projects"][0]["review"]
                self.assertIsNone(review["fields"][2]["candidate"])
                self.assertFalse(row.get("planned_estimate"))

    def test_completion_records_floor_and_beijing_day_once(self):
        replies = [post(3, APPROVED), post(5, FINISHED, "2026-12-18T16:10:23Z")]
        row = self.refresh(*replies, bucket="completion")
        self.assertEqual(row["actual_completion"], "")
        field = tracking_review.preview(tracking.load())["projects"][0]["review"]["fields"][2]
        self.assertEqual(field["candidate"], "2026-12-19")
        self.assertEqual(field["evidence"][-1]["post_number"], 5)
        self.assertNotIn("date_sources", row)
        self.assertEqual(self.refresh(*replies, bucket="completion"), row)

    def test_do_not_read_quoted_decisions_or_sample_code(self):
        for tag in ("blockquote", "aside", "pre", "code"):
            with self.subTest(tag=tag):
                row = self.refresh(post(2, f"<{tag}>{FINISHED}</{tag}>\n{APPROVED}"))
                self.assertEqual([e["status"] for e in row["stages"] if e["post_number"]],
                                 ["Submitted", "In-Progress"])

    def test_old_fields_protected_but_later_posts_still_recorded(self):
        old = dict(topic_id="11446", start_date="2026-12-07", planned_completion="2027-01-04",
                   actual_completion="2026-12-17", manual_update_weekdays={"0": "周一"},
                   update_channels="手填渠道", update_date="2026-12-28", notes="keep")
        tracking.save({"projects": [old]})
        original = tracking.PROJECT_TRACKING_PATH.read_bytes()
        self.assertEqual(tracking.load()["projects"][0], old)
        self.assertEqual(tracking.PROJECT_TRACKING_PATH.read_bytes(), original)
        for scope in ("active", "all"):
            row = self.refresh(post(3, CONDITIONAL), scope=scope)
            self.assertEqual({k: row[k] for k in old}, old)
            self.assertFalse(row.get("date_sources"))
            self.assertEqual(row["update_schedule"][0]["weekday"], "周一")
        row = self.refresh(post(3, APPROVED), post(7, FINISHED, "2027-01-20"),
                           bucket="completion", topic_ids={"11446"})
        self.assertEqual(row["stages"][-1]["post_number"], 7)
        self.assertEqual({k: row[k] for k in old}, old)
        self.assertFalse(row.get("date_sources"))

    def test_finish_before_existing_start_is_not_written(self):
        tracking.save({"projects": [dict(topic_id="11446", start_date="2026-12-21")]})
        self.assertFalse(self.refresh(post(3, FINISHED), bucket="completion").get("actual_completion"))

    def test_import_does_not_overwrite_or_relabel_unknown_existing_values(self):
        old = dict(topic_id="11446", start_date="2026-12-10", planned_completion="2027-01-04",
                   actual_completion="2026-12-17", manual_update_weekdays={"1": "周一"},
                   update_channels="记录；手填渠道", update_date="2026-12-28")
        data = {"名称": "ckb-cycle-tools", "提案链接": "https://talk.nervos.org/t/11446", "开始日期": "2026-12-21",
                "计划结项日期": "2027-01-15", "实际结项日期": "2027-01-11",
                "约定更新": "新渠道", "约定更新日期": "2027-01-08"}
        csv = ",".join(data) + "\n" + ",".join(data.values())
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            archive.writestr("export/items.csv", csv)

        class Notion:
            def database_data_source_id(self, key):
                return key

            def retrieve_data_source(self, key):
                return {"properties": data}

            def query(self, key):
                return [{"properties": {k: {"type": "rich_text", "rich_text": [{"plain_text": v}]}
                                        for k, v in data.items()}}]

        for method, value in [(tracking.import_text, csv), (tracking.import_notion_zip, raw.getvalue()),
                              (tracking.import_notion_once, Notion())]:
            with self.subTest(method=method.__name__):
                tracking.save({"projects": [old]})
                result = method(value, board("completion"))
                self.assertGreater(result["imported"], 0)
                row = result["projects"][0]
                self.assertEqual({k: row[k] for k in old}, old)
                self.assertEqual(row["update_schedule"][1]["weekday"], "周一")
                self.assertFalse(row.get("date_sources"))

    def test_import_preserves_new_valid_dates_and_quarantines_conflicts(self):
        header = "提案链接,开始日期,计划结项日期,实际结项日期\nhttps://talk.nervos.org/t/11446,"
        text = header + "2026-12-21,2026-12-10,2026-12-17"
        row = tracking.import_text(text, board("in_progress"))["projects"][0]
        self.assertEqual(row["start_date"], "2026-12-21")
        self.assertEqual(row["date_sources"]["start_date"], {"kind": "import", "value": "2026-12-21"})
        self.assertFalse(row.get("planned_completion"))
        self.assertFalse(row.get("actual_completion"))
        row = tracking.import_text(header + "2026-12-21,2027-01-14,2027-01-15",
                                   board("completion"))["projects"][0]
        self.assertFalse(row["actual_completion"])
        self.assertFalse(row["planned_completion"])
        self.assertEqual(row["import_candidates"]["actual_completion"], ["2026-12-17", "2027-01-15"])
        self.assertEqual(row["import_candidates"]["planned_completion"], ["2026-12-10", "2027-01-14"])


if __name__ == "__main__":
    unittest.main()
