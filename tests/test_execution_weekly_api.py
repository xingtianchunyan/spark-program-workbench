"""Real HTTP, SQLite and review queue. No Talk writes or external model calls."""
import json
import unittest
from unittest.mock import patch

import test_unified_minutes_api as api
from spark_web import weekly_minutes, weekly_roster
from spark_web.execution_decisions import COMBINED, INTERIM


class ExecutionWeeklyApi(unittest.TestCase):
    def setUp(self):
        f = self.fixture = api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.store.transaction() as conn:
            cards = {"601": dict(title="MeterNet", bucket="in_progress")}
            api.agenda_rounds.sync(conn, api.WEEK, cards, [], api.server.utcnow())
            weekly_roster.capture(conn, api.WEEK, refreshed=dict(items=dict(
                in_progress=[dict(post_id="601", latest_op_floor=5)])))
        self.enterContext(patch.object(api.server.legacy, "fetch_topic", return_value=dict(
            id=601, title="MeterNet", tags=["In-Progress"])))
        self.enterContext(patch.object(api.server.legacy, "save_data", side_effect=f.app.data.update))
        self.enterContext(patch.object(api.server.legacy, "ai_credentials", return_value=("kimi", "", "")))
        f.app.tracker.TEMPLATES.update({name: dict(template=name)
                                       for name in ("里程碑评审", "周报互动-轻柔提醒", "打款通知")})

    def row(self):
        return self.fixture.rows()["601"]

    def record(self):
        return next(r for r in self.fixture.get()["records"] if r["topic_id"] == "601")

    def send(self, decision, expected=200, *, path=api.CONFIRM, **fields):
        f = self.fixture
        status, body = f.call(path, dict(f.ref(self.row()), week=api.WEEK, decision=decision, **fields))
        self.assertEqual(status, expected, body)
        return body

    def receipt(self):
        f = self.fixture
        self.assertEqual(self.row()["status"], "待定论 · 需回复")
        self.assertFalse(self.row()["selectable"])
        self.send(INTERIM, note="PRIVATE 未通过评审，建议支付 40%")
        self.assertIn("起草阶段性回复", self.record()["tasks"])
        self.assertTrue(self.row()["selectable"])
        payload = f.plan(self.row())
        status, result = f.call(api.DRAFT, payload)
        self.assertEqual(status, 200, result)
        self.assertRegex(result["content"], "仍在评审中|still reviewing")
        self.assertNotRegex(result["content"], "PRIVATE|40%|未通过评审|分歧|拨款")
        self.assertIn("未调用模型", result["prompt"])
        self.assertFalse(f.app.ai_calls)
        self.assertEqual(self.row()["status"], "已起草")
        self.assertIn(f.call(api.DRAFT, payload)[0], (400, 409))
        self.assertFalse(f.app.ai_calls)
        return f.store.review_document(result["draft_id"])["basis"]

    def test_applicant_update_without_votes_can_be_acknowledged(self):
        self.receipt()
        self.assertFalse(self.record().get("opinions"))

    def test_one_vote_can_be_acknowledged_with_no_model_even_without_credentials(self):
        self.fixture.vote("601", "通过", "PRIVATE 应该支付 40%", members=(api.A,))
        self.send("通过评审", 400)
        self.send(INTERIM, 400, path=api.SUGGEST)
        basis = self.receipt()
        self.assertEqual(basis["committee_opinions"]["items"][0]["note"], "PRIVATE 应该支付 40%")

    def test_manual_decision_despite_split_vote_never_changes_ballots(self):
        f = self.fixture
        f.vote("601", "通过", members=(api.A,))
        f.vote("601", "拒绝", members=(api.B,))
        before = self.record()["opinions"]
        self.assertEqual(self.row()["status"], "待定论 · 需回复")
        self.send("未通过评审", path="/api/weekly-minutes/edit", note="缺少 M2 验收材料")
        self.assertEqual(self.row()["source"], "manual")
        self.assertTrue(self.row()["selectable"])
        status, result = f.call(api.DRAFT, f.plan(self.row()))
        self.assertEqual(status, 200, result)
        self.assertIn("未通过评审", result["prompt"])
        self.assertEqual(before, self.record()["opinions"])

    def test_silence_and_combined_actions_have_distinct_followups(self):
        f = self.fixture
        f.vote("601", "通过", "M2 已核实")
        self.send(COMBINED, 400, budget="120%")
        self.send(COMBINED, budget="40%")
        self.assertIn("跟进付款并核对交易", self.record()["tasks"])
        self.assertIn("起草正式回复", self.record()["tasks"])
        old = f.plan(self.row())
        self.send("暂无沟通", path="/api/weekly-minutes/edit", budget="")
        self.assertEqual(self.row()["status"], "无需回复")
        self.assertFalse(self.record()["tasks"])
        self.assertIn(f.call(api.DRAFT, old)[0], (400, 409))
        self.assertFalse(f.app.ai_calls)

    def test_deferred_without_ballots_blocks_drafts_until_reconfirmed(self):
        self.send(INTERIM)
        with self.fixture.store.transaction() as conn:
            weekly_minutes.defer(conn, "601", api.WEEK)
        self.assertEqual(self.row()["status"], "已暂缓")
        self.assertFalse(self.row()["selectable"])
        self.assertNotIn("起草阶段性回复", self.record()["tasks"])
        self.send(INTERIM)
        self.assertTrue(self.row()["selectable"])

    def test_unedited_import_and_raw_editor_cannot_authorize_invalid_disbursement(self):
        row = dict(project="MeterNet", decision=COMBINED, budget="110%")
        for endpoint in ("/api/meetings", "/api/meetings/m1/update"):
            status, data = self.fixture.call(endpoint, dict(resolutions=[row]))
            self.assertEqual(status, 400, data)
            self.assertIn("100%", data["error"])
        self.assertEqual(len(self.fixture.app.data["meetings"]), 1)

    def test_ai_parse_preserves_negative_and_explicit_conditional_labels(self):
        rows = [dict(project="A", decision=d, weekly_phase="pending", talk_file="bad") for d in
                ("未通过评审", COMBINED, "有条件通过", "暂无沟通")]
        with patch.object(api.server.legacy, "ai_credentials", return_value=("kimi", "test", "")), \
                patch.object(api.server, "_call_ai", return_value=(json.dumps(dict(resolutions=rows)), None)):
            status, data = self.fixture.call("/api/meetings/parse", {"mode": "ai", "text": "测试"})
        self.assertEqual(status, 200, data)
        parsed = data["parsed"]["resolutions"]
        self.assertEqual([row["decision"] for row in parsed], [row["decision"] for row in rows])
        self.assertTrue(all("talk_file" not in row and "weekly_phase" not in row for row in parsed))
