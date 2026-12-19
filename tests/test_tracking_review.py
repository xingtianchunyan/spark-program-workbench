"""All mutations here are against isolated synthetic tracking files."""
from copy import deepcopy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import project_tracking as pt, tracking_review as tr

APPROVED = "The committee has approved your proposal."
DONE = "The committee has approved the project's completion."
CLOSED = "The committee has decided to close the project."
CLAIM = "We started work on December 8, 2024. Planned completion date: 5 January 2025."


def post(floor, text, author="hanssen", day="2024-12-11"):
    return dict(post_number=floor, username=author, cooked=text, created_at=day)


class Review(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(root, "review.json")
        self.enterContext(patch.object(pt, "PROJECT_TRACKING_PATH", self.path))
        self.first = post(1, "Timeline: 4 weeks from approval", "owner", "2024-12-02")
        self.approved = post(3, APPROVED, day="2024-12-05")
        self.claim = post(4, CLAIM, "owner")
        self.seed()

    def seed(self, **changes):
        row = dict(topic_id="404", current_status="In-Progress", proposal_date="2024-12-02",
                   start_date="", planned_completion="", actual_completion="", notes="preserve")
        pt.save({"projects": [{**row, **changes}], "extra": {"a": 1}})

    def refresh(self, *replies, status="in_progress", partial=False):
        data = {"board_whitelist": {}, "classified": {status: [{"id": 404}]}}
        shot = dict(id=404, post_stream=dict(posts=[self.first, *replies]), _fetch_incomplete=partial)
        state = pt.refresh_from_forum(data, lambda key: deepcopy(shot), scope="all")
        self.assertEqual(len(state["refresh_errors"]), int(partial), state["refresh_errors"])
        return self.review()

    def row(self):
        return pt.load()["projects"][0]

    def review(self):
        return tr.preview(pt.load(), can_review=True)["projects"][0]["review"]

    def act(self, action="accept", field="start_date", **data):
        req = {"topic_id": "404", "field": field, "action": action, "version": self.review()["version"], **data}
        return tr.decide(req, "liaison")["projects"][0]

    def test_projection_without_save_fetch_or_hidden_undo_state(self):
        self.refresh(self.approved, self.claim)
        self.act("defer")
        raw = self.path.read_bytes()
        state, before = pt.load(), pt.load()
        with patch.object(pt, "save", side_effect=AssertionError), patch.object(pt, "fetch_topic", side_effect=AssertionError):
            result = tr.preview(state)
            self.assertEqual(tr.preview(state), result)
            view = result["projects"][0]
            self.assertNotIn("date_review_log", view)
            self.assertNotIn("date_reviews", view)
            self.assertFalse(view["review"]["history"][0]["can_undo"])
        self.assertEqual(state, before)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_project_and_field_isolation_on_accept_and_undo(self):
        self.seed(start_date="2024-12-02", date_sources={"start_date": {"kind": "import", "value": "2024-12-02"}})
        first = self.refresh(self.approved, self.claim)
        self.assertEqual(first, self.refresh(self.approved, self.claim))
        self.assertEqual([f["candidate"] for f in first["fields"]], ["2024-12-08", "2025-01-05", None])
        state = pt.load()
        state["projects"].append({"topic_id": "700", "notes": "unrelated"})
        pt.save(state)
        result = self.act(value="2024-11-01")
        self.assertEqual(result["start_date"], "2024-12-08")
        self.assertEqual(result["date_sources"]["start_date"]["post_number"], 4)
        self.assertFalse(result["planned_completion"])
        self.assertEqual(self.refresh(self.approved, self.claim)["fields"][0]["status"], "accepted")
        self.assertEqual(self.review()["version"], result["review"]["version"])
        undo = self.act("undo", history_id=result["review"]["history"][0]["id"])
        self.assertEqual(undo["date_sources"]["start_date"], {"kind": "import", "value": "2024-12-02"})
        self.assertEqual(undo["start_date"], "2024-12-02")
        self.assertEqual(undo["notes"], "preserve")
        self.assertEqual(pt.load()["extra"], {"a": 1})
        self.assertEqual(pt.load()["projects"][1], state["projects"][1])
        self.assertEqual(len(self.review()["history"]), 2)
        self.assertFalse(any(h["can_undo"] for h in self.review()["history"]))

    def test_stale_edits_and_same_value_new_editor_never_overwritten(self):
        old = self.refresh(self.approved, self.claim)
        change = self.act()
        history_id = change["review"]["history"][0]["id"]
        with self.assertRaises(tr.Conflict):
            self.act("defer", version=old["version"])
        self.act("manual", value=change["start_date"], reason="复核更新")
        with self.assertRaises(tr.Conflict):
            self.act("undo", history_id=history_id)
        latest = self.review()["history"][0]["id"]
        data = pt.load()
        data["projects"][0]["date_sources"]["start_date"]["user"] = "another"
        pt.save(data)
        with self.assertRaises(tr.Conflict):
            self.act("undo", history_id=latest)
        self.assertEqual(self.row()["date_sources"]["start_date"]["user"], "another")

    def test_edited_old_post_withdraws_suggestion_without_silent_correction(self):
        before = self.refresh(self.approved, self.claim)
        self.act("keep")
        self.assertEqual(self.refresh(self.approved, self.claim)["fields"][0]["status"], "kept")
        edited = dict(self.claim, cooked=CLAIM.replace("December 8", "December 9"))
        after = self.refresh(self.approved, edited)
        self.assertNotEqual(before["version"], after["version"])
        self.assertEqual(after["fields"][0]["status"], "pending")
        self.assertEqual(after["fields"][0]["candidate"], "2024-12-09")
        self.assertFalse(after["history"][0]["can_undo"])
        self.act()
        result = self.refresh(self.approved, dict(edited, hidden=True))
        self.assertEqual(result["fields"][0]["status"], "pending")
        self.assertIsNone(result["fields"][0]["candidate"])
        self.assertEqual(self.row()["start_date"], "2024-12-09")

    def test_withdrawn_completion_or_missing_posts_do_not_authorize_clearing(self):
        self.seed(actual_completion="2024-12-11")
        first = self.refresh(self.approved)
        self.assertEqual(first["fields"][2]["candidate"], "")
        later = self.refresh(self.approved, partial=True)
        self.assertIsNone(later["fields"][2]["candidate"])
        self.assertTrue(later["issues"])
        with self.assertRaises(ValueError):
            self.act(field="actual_completion", reason="clear")
        self.refresh(self.approved)
        with self.assertRaises(ValueError):
            self.act(field="actual_completion")
        after = self.act(field="actual_completion", reason="误取立项通知")
        self.assertFalse(after["actual_completion"])
        self.assertEqual(after["review"]["fields"][2]["status"], "accepted")
        after = self.act("undo", "actual_completion", history_id=after["review"]["history"][0]["id"])
        self.assertEqual(after["actual_completion"], "2024-12-11")

    def test_status_only_legacy_and_competing_rounds_have_no_final_candidate(self):
        self.seed(current_status="Completion", stages=[{"post_number": 7, "status": "Completion",
                                                        "date": "2024-12-11"}])
        self.assertIsNone(self.review()["fields"][2]["candidate"])
        for replies in ([], [self.approved, post(6, CLOSED), post(8, APPROVED), post(9, DONE)],
                        [self.approved, post(8, APPROVED), post(9, DONE)]):
            review = self.refresh(*replies, status="completion")
            self.assertIsNone(review["fields"][2]["candidate"])
            if replies:
                self.assertEqual(review["round"], 2)
        final = self.refresh(self.approved, post(9, DONE, day="2024-12-10T16:01:00Z"), status="completion")
        self.assertEqual(final["fields"][2]["candidate"], "2024-12-11")
        accepted = self.act(field="actual_completion")
        self.assertEqual(accepted["date_sources"]["actual_completion"]["post_number"], 9)
        self.assertEqual(accepted["actual_completion"], "2024-12-11")
        closed = self.refresh(self.approved, post(9, CLOSED), status="closure")
        self.assertEqual(closed["fields"][2]["candidate"], "")
        self.assertEqual(self.row()["actual_completion"], "2024-12-11")

    def test_manual_defer_and_keep_do_not_turn_into_automatic_import(self):
        self.seed(import_candidates={"start_date": ["2024-12-05"]})
        self.refresh(self.approved)
        row = self.act()
        self.assertNotIn("post_number", row["date_sources"]["start_date"])
        self.act("manual", value="", reason="实际开工待补")
        deferred = self.act("defer", "planned_completion")
        self.assertEqual(deferred["review"]["fields"][1]["status"], "deferred")
        self.act("keep")
        old = self.row()
        data = {"board_whitelist": {}, "classified": {"in_progress": [{"id": 404}]}}
        for _ in range(2):
            pt.import_text("提案链接,开始日期\nhttps://talk.nervos.org/t/404,2024-12-05", data)
        self.assertFalse(self.row()["start_date"])
        self.assertEqual(self.row()["date_sources"], old["date_sources"])
        self.assertEqual(self.row()["date_reviews"], old["date_reviews"])

    def test_extension_without_date_blocks_old_import(self):
        self.seed(import_candidates={"planned_completion": ["2025-01-05"]})
        row = self.refresh(self.approved, self.claim, post(5, "The committee has approved the extension."))
        self.assertIsNone(row["fields"][1]["candidate"])
        self.assertTrue(any(e.get("conflict") for e in row["fields"][1]["evidence"]))

    def test_reject_inconsistent_manual_edits_and_ineligible_actions(self):
        self.seed(start_date="2024-12-09", planned_completion="2025-01-05")
        contents = self.path.read_bytes()
        for key, value in (("start_date", "2024-12-01"), ("start_date", "2025-01-06"),
                           ("start_date", "9999-01-01"), ("planned_completion", "2024-12-08"),
                           ("start_date", "2024-02-31"), ("start_date", "2024-12-09T00:01:00"),
                           ("actual_completion", "2024-12-15"), ("notes", "2024-12-10")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.act("manual", key, value=value, reason="修改")
        for data in (dict(value=""), dict(reason="no value"), dict(reason="x"*501, value="")):
            with self.assertRaises(ValueError):
                self.act("manual", **data)
        with self.assertRaises(ValueError):
            self.act("batch")
        self.assertEqual(self.path.read_bytes(), contents)

    def test_structured_zone_retained_and_refresh_clocks_separate(self):
        timing = [{"confirmed": True, "weekday": "周六", "timezone": "UTC+1", "time": "22:00"}]
        self.seed(update_schedule=timing)
        self.refresh(self.approved)
        self.assertEqual(self.row()["update_schedule"], timing)
        initial = pt.load()["forum_refreshed_at"]
        self.act("keep")
        self.assertEqual(pt.load()["forum_refreshed_at"], initial)
        self.assertIn("last_reviewed_at", pt.load())
        self.refresh(self.approved, partial=True)
        self.assertEqual(pt.load()["forum_refreshed_at"], initial)
        self.assertNotIn("funding_synced_at", pt.load())

    def test_bilingual_report_date_is_separate_from_publication_and_decision(self):
        template = ("结项评价 / Final Evaluation\n完成日期 / Completion Date：2024年12月10日\n"
                    "评价摘要 / Evaluation Summary\n开发者完成了项目。")
        result = self.refresh(self.approved, post(5, template), status="completion")
        self.assertIsNone(result["fields"][2]["candidate"])
        report = next(x for x in result["signals"] if x["kind"] == "completion_report")
        self.assertEqual(report["value"], "2024-12-10")
        conflicting = template + "最终于2024年12月11日获委员会确认完成。"
        review = self.refresh(self.approved, post(5, DONE), post(6, conflicting), status="completion")
        self.assertIsNone(review["fields"][2]["candidate"])
        self.assertEqual([e["value"] for e in review["signals"] if e.get("conflict")],
                         ["2024-12-10", "2024-12-11"])
        repeated = template + "回顾此前的回复。\n" + DONE
        self.refresh(self.approved, post(6, repeated), status="completion")
        self.assertFalse(any(e.get("post_number") == 6 for e in self.row()["stages"]))
        earlier = template.replace("2024年", "2023年")
        self.assertTrue(self.refresh(self.approved, post(6, earlier), status="completion")["signals"][0]["conflict"])
        review = self.refresh(self.approved, post(6, conflicting, "owner"), status="completion")
        self.assertFalse(any(s["kind"] == "completion_report" for s in review["signals"]))

    def test_application_closure_is_not_a_grant(self):
        text = '由于本提案停止互动已经超过两个月，因此委员会决定将它设定为“已关闭”状态。'
        review = self.refresh(post(3, text), status="closure")
        row = self.row()
        self.assertEqual(row["review_status"], "待核对")
        self.assertEqual(row["stages"][-1]["post_number"], 3)
        self.assertIsNone(review["fields"][2]["candidate"])
        self.assertIsNone(pt._event_status("如果" + text))
        self.assertEqual(pt._event_status("The Spark Committee has approved the project for completion."), "Completion")
        self.assertIsNone(pt._event_status("The Spark Committee has approved the milestone for completion."))

    def test_ordinary_reply_invalidates_browser_version_but_preserves_review(self):
        self.refresh(self.approved, self.claim)
        saved = self.act()["review"]
        later = self.refresh(self.approved, self.claim, post(6, "Thanks for the progress.", "other"))
        self.assertNotEqual(saved["version"], later["version"])
        self.assertEqual(later["fields"][0]["status"], "accepted")
        with self.assertRaises(tr.Conflict):
            self.act("manual", version=saved["version"], value="", reason="outdated")

    def test_legacy_floor_needs_new_matching_evidence(self):
        self.seed(current_status="Completion", actual_completion="2024-12-11",
                  date_sources={"actual_completion": {"kind": "committee", "post_number": 8, "value": "2024-12-11"}})
        self.assertEqual(self.review()["fields"][2]["status"], "pending")
        self.assertEqual(self.refresh(self.approved, post(7, DONE), status="completion")["fields"][2]["status"],
                         "pending")
        self.assertEqual(self.refresh(self.approved, post(8, DONE), status="completion")["fields"][2]["status"],
                         "verified")
