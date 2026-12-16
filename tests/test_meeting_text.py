"""Keep speech attribution and proposed minutes isolated from financial decisions."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from spark_web import agenda_rounds, legacy, live_meeting, minute_suggestion, voice_vocabulary
from spark_web.storage import ReviewConflict, Store, utcnow

WEEK = "2026-12-16"
HOST = "xingtianchunyan"


class MeetingText(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "meeting.db")
        with self.store.transaction() as db:
            agenda_rounds.sync(db, WEEK, {
                "101": dict(bucket="pre_review", title="Spark | ckb-cycle-tools"),
                "102": dict(bucket="pending", title="CellCat"),
            }, [], utcnow())
        self.enterContext(patch.object(legacy, "_MEETING_ITEMS", {}))
        self.enterContext(patch.object(legacy, "_APPLICANT_SNAPSHOT", {}))
        self.enterContext(patch.object(legacy, "ai_credentials", return_value=("test", "dummy", "model")))

    def context(self, member=HOST, topic="101"):
        return voice_vocabulary.context(self.store, member, topic, WEEK)

    def test_ecosystem_and_project_terms_without_recordings_or_prior_notes(self):
        legacy._APPLICANT_SNAPSHOT["101"] = [{"text": "See github.com/tun/DemoRepo and x@example.com."}]
        words = self.context()
        for term in ("ckb-cycle-tools", "DemoRepo", "差分火焰图", "Fiber", "JoyID", "Spark Program"):
            self.assertIn(term, words["terms"])
        self.assertNotIn("ckb-cycle-tools", self.context(topic="102")["terms"])
        self.assertNotIn("x@example.com", str(words))
        self.assertEqual(words["corrections"]["six k b"], "CKB")
        self.assertNotIn("GM", words["corrections"])
        self.assertNotIn("nervous", words["corrections"])

    def test_scoped_edits_delete_and_guard(self):
        def save(before, after):
            voice_vocabulary.save(self.store, HOST, "102", {"from": before, "to": after})
        save("塞尔猫", "CellCat")
        self.assertEqual(self.context(topic="102")["personal"], {"塞尔猫": "CellCat"})
        self.assertFalse(self.context("hanssen", "102")["personal"])
        self.assertFalse(self.context()["personal"])
        for before, after in [("400", "500"), ("同意", "拒绝"), ("允许", "不允许"), ("启动", "拨款")]:
            with self.assertRaises(ValueError):
                save(before, after)
        save("塞尔猫", "")
        self.assertFalse(self.context(topic="102")["personal"])

    def test_polish_never_votes_or_writes_and_rejects_amount_changes(self):
        data = dict(topic_id="101", week=WEEK, text="嗯，暂缓 400 美元。")
        call = Mock(return_value=("暂缓 400 美元。", None))
        result = voice_vocabulary.polish(self.store, HOST, data, call)
        self.assertEqual(result["text"], "暂缓 400 美元。")
        call.return_value = ("暂缓 500 美元。", None)
        with self.assertRaises(ValueError):
            voice_vocabulary.polish(self.store, HOST, data, call)
        self.assertFalse(self.store.query("SELECT * FROM meeting_opinions"))

    def test_meeting_suggestion_is_review_only_and_drops_stale_responses(self):
        live_meeting.action(self.store, HOST, WEEK, dict(action="start", topics=["101"]))
        for user in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("101", WEEK, user, "待定", "补充 run log。\n仅供内部：内部资料")
        state = live_meeting.state(self.store, HOST, WEEK)
        data = dict(session_id=state["session_id"], token=state["token"])
        def suggest(call, user=HOST):
            return minute_suggestion.suggest(self.store, user, WEEK, data, call)
        call = Mock(return_value=("补充 run log。", None))
        with self.assertRaises(PermissionError):
            suggest(call, "hanssen")
        call.assert_not_called()
        self.assertEqual(suggest(call)["text"], "补充 run log。")
        prompt = call.call_args.args[3]
        self.assertNotIn("内部资料", prompt)
        self.assertNotIn("zz_tovarishch", prompt)
        call.return_value=("建议拨款 400 美元", None)
        with self.assertRaises(ValueError):
            suggest(call)
        def change(*a, **k):
            self.store.save_meeting_opinion("101", WEEK, "hanssen", "待定", "请提供视频。")
            return "补充 run log。", None
        with self.assertRaises(ReviewConflict):
            suggest(change)
        self.assertEqual(live_meeting.state(self.store, HOST, WEEK)["index"], 0)
        self.assertFalse(self.store.query("SELECT * FROM review_drafts"))
