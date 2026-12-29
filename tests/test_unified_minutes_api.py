"""The week index, decisions and checked-only drafting through HTTP + temporary SQLite."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_meeting_draft_api as fixture
from spark_web import agenda_rounds, live_meeting, role_reply_templates, server


WEEK = "2026-12-09"
HOST, A, B, C = "xingtianchunyan", "hanssen", "zz_tovarishch", "yixiu.ckbfans.bit"
RECORDS, PLAN, DRAFT = "/api/business-records", "/api/ai/meeting-drafts/plan", "/api/ai/draft"
CONFIRM, SUGGEST = "/api/weekly-minutes/confirm", "/api/weekly-minutes/suggest"


class UnifiedMinutesApi(unittest.TestCase):
    def setUp(self):
        self.app = fixture.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.store, self.call = self.app.store, self.app.call
        self.manual = self.app.meeting
        self.manual["date"] = "2026-12-15"
        self.manual["resolutions"][0].update(decision="待定", budget="", note="请补充集成记录。")
        self.manual["resolutions"][1]["note"] = "请演示本地流程。"
        # Match the disk loader's fresh object on every read, without touching user files.
        self.enterContext(patch.object(server.legacy, "load_data", side_effect=lambda: deepcopy(self.app.data)))
        self.enterContext(patch.object(server.legacy, "load_cache", return_value={}))
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server.project_tracking, "stage_history", return_value=[]))
        self.pre_reviews = self.enterContext(patch.object(server, "_pre_review_decisions", return_value=[]))
        self.enterContext(patch.object(server.legacy, "ai_credentials", return_value=("kimi", "fake", "test")))
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, WEEK, {topic: dict(title="Project " + topic, bucket="pending")
                                            for topic in ("101", "303", "404")}, [], server.utcnow())

    def submit_offline(self, path, payload):
        status, reply = self.call(path, payload)
        self.assertEqual(status, 409, reply)
        proof = dict(fingerprint=reply["minutes_confirmation"]["fingerprint"],
                     source="线下会议记录", held_on="2026-12-15", participants=[A, B],
                     reason="已核对两人确认的书面决议和金额")
        return self.call(path, dict(payload, minutes_confirmation=proof))

    def vote(self, topic, decision="待定", note="请补充演示。", members=(A, B)):
        for name in members:
            self.store.save_meeting_opinion(topic, WEEK, name, decision, note)

    def get(self, path=RECORDS):
        code, body = self.call(path)
        self.assertEqual(code, 200, body)
        self.assertEqual([w["week"] for w in body["weeks"]], [WEEK])
        return body

    def rows(self):
        rows = self.get()["weeks"][0]["rows"]
        return {r["topic_id"]: r for r in rows}

    @staticmethod
    def ref(row):
        return dict(key=row["key"], revision=row["revision"])

    def selection(self, row):
        return dict(week=WEEK, meeting_id=row["meeting_id"], minutes_selection=[self.ref(row)])

    def plan(self, row):
        request = dict(self.selection(row), template=role_reply_templates.AUTO_TEMPLATE)
        code, plan = self.call(PLAN, request)
        self.assertEqual(code, 200, plan)
        self.assertEqual(plan["total"], 1)
        item, = plan["items"]
        self.assertTrue(item["selected"], item)
        for key in ("topic_id", "resolution_index", "resolution_fingerprint"):
            self.assertEqual(item[key], row[key])
        return dict(self.app.draft_payload(item), **self.selection(row),
                    opinion_fingerprint=(item.get("committee_opinions") or {}).get("fingerprint", ""))

    def test_workbench_and_refresh_agree_on_manual_async_and_hosted_rows(self):
        self.vote("101", "拒绝", "保留原始意见")
        self.vote("303")
        live_meeting.action(self.store, HOST, WEEK, dict(action="start", topics=["404"]))
        self.vote("404", members=(A, B, C))
        pending = self.rows()["404"]
        self.assertFalse(pending["selectable"] or pending["confirmable"])
        attempt = dict(self.ref(pending), week=WEEK, decision="待定", note="提前确认")
        self.assertIn(self.call(CONFIRM, attempt)[0], (400, 409))
        room = live_meeting.state(self.store, HOST, WEEK)
        self.assertEqual(room["index"], 0)
        live_meeting.action(self.store, HOST, WEEK, dict(action="next", session_id=room["session_id"],
                            revision=room["revision"], token=room["token"], decision="待定", note="会中确认"))
        workbench = self.get("/api/workbench")
        data = self.get()
        self.assertEqual(workbench["weeks"], data["weeks"])
        week, = data["weeks"]
        self.assertEqual(week["end"], "2026-12-15")
        self.assertCountEqual(week["meeting_ids"], ["m1", "async-" + WEEK])
        self.assertCountEqual([m["id"] for m in data["meetings"]], week["meeting_ids"])
        self.assertCountEqual([(r["topic_id"], r["source"]) for r in week["rows"]],
                              [("101", "manual"), ("202", "manual"), ("303", "async"), ("404", "host")])
        rows = self.rows()
        self.assertEqual((rows["101"]["decision"], rows["101"]["note"]), ("待定", "请补充集成记录。"))
        self.assertEqual(rows["404"]["note"], "会中确认")
        self.assertTrue(all(row["selectable"] for row in rows.values()))
        record = next(r for r in data["records"] if r["topic_id"] == "101")
        self.assertCountEqual([(o["username"], o["note"]) for o in record["opinions"]],
                              [(A, "保留原始意见"), (B, "保留原始意见")])
        self.assertEqual(self.app.ai_calls, [])
        status, reply = self.call(DRAFT, self.plan(rows["101"]))
        self.assertEqual(status, 200, reply)
        self.assertIn("请补充集成记录", reply["prompt"])
        self.assertNotIn("保留原始意见", reply["prompt"])
        saved = self.store.review_document(reply["draft_id"])["basis"]
        self.assertEqual(saved["committee_opinions"]["items"], record["opinions"])

    def test_checked_subset_from_both_sources_keeps_indices_and_skips_replays(self):
        self.vote("101")
        self.vote("303")
        self.vote("404")
        rows = self.rows()
        selected = [rows["202"], rows["404"]]
        self.assertEqual([r["resolution_index"] for r in selected], [1, 2])
        with patch.object(server.legacy, "fetch_topic", side_effect=self.app.fetch_topic) as fetch:
            payloads = [self.plan(r) for r in selected]
            self.assertEqual([str(c.args[0]) for c in fetch.call_args_list], ["202", "404"])
        self.assertFalse(self.app.ai_calls)
        for payload in payloads:
            status, reply = self.call(DRAFT, payload)
            self.assertEqual(status, 200, reply)
            self.assertTrue(reply["draft_id"])
            calls = len(self.app.ai_calls)
            self.assertEqual(self.call(DRAFT, payload)[0], 409)
            self.assertEqual(len(self.app.ai_calls), calls)
        saved = self.store.query("SELECT topic_id,reply_week,status FROM review_drafts")
        self.assertCountEqual([(d["topic_id"], d["reply_week"], d["status"]) for d in saved],
                              [("202", WEEK, "pending"), ("404", WEEK, "pending")])
        self.assertEqual({t for t, r in self.rows().items() if r["selectable"]}, {"101", "303"})

    def test_prior_manual_round_does_not_block_or_flag_a_new_round(self):
        self.vote("101", "拒绝", "旧轮次原话")
        self.store.restart_agenda("101", WEEK, self.store.agenda_context("101", WEEK)["token"], HOST)
        self.vote("101", "待定", "请补充本轮说明。")
        rows = {r["round"]: r for r in self.get()["weeks"][0]["rows"] if r["topic_id"] == "101"}
        self.assertEqual(set(rows), {"1", "2"})
        self.assertFalse(rows["1"]["selectable"])
        self.assertTrue(rows["2"]["selectable"])
        status, result = self.call(DRAFT, self.plan(rows["2"]))
        self.assertEqual(status, 200, result)
        self.assertNotIn("旧轮次原话", result["prompt"])
        record = next(r for r in self.get()["records"] if r["topic_id"] == "101")
        self.assertEqual(record["drafts"][0]["reasons"], [])
        self.assertEqual({o["note"] for o in record["past_rounds"][0]["items"]}, {"旧轮次原话"})

    def test_selection_cannot_switch_topics_or_consume_stale_manual_decisions(self):
        self.vote("303")
        rows = self.rows()
        first, second = rows["101"], rows["202"]
        for request in (dict(self.selection(first), minutes_selection=[]),
                        dict(self.selection(first), minutes_selection=[self.ref(first)] * 2),
                        dict(self.selection(first), week="2026-12-02"),
                        dict(self.selection(first), minutes_selection=[self.ref(first), self.ref(rows["303"])])):
            self.assertIn(self.call(PLAN, request)[0], (400, 409))
        payload = self.plan(second)
        self.assertIn(self.call(DRAFT, dict(payload, **self.selection(first)))[0], (400, 409))
        self.assertEqual(self.call(DRAFT, dict(payload, target_id=1, target_revision="old"))[0], 400)
        self.manual["resolutions"][1]["note"] = "改为补充录屏。"
        self.assertEqual(self.call(PLAN, self.selection(second))[0], 409)
        self.assertEqual(self.call(DRAFT, payload)[0], 409)
        self.assertFalse(self.app.ai_calls)
        self.assertFalse(self.store.review_drafts())

    def test_multi_selection_generates_one_at_a_time_and_blocks_viewers(self):
        rows = self.rows()
        selected = [self.ref(rows[t]) for t in ("202", "101")]
        request = dict(self.selection(rows["202"]), minutes_selection=selected)
        code, plan = self.call(PLAN, request)
        self.assertEqual(code, 200, plan)
        self.assertCountEqual([item["topic_id"] for item in plan["items"]], ["101", "202"])
        payload = self.plan(rows["202"])
        self.assertEqual(self.call(DRAFT, dict(payload, minutes_selection=selected))[0], 400)
        with self.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE username='operator'")
        self.assertFalse(self.get()["can_confirm_week"])
        self.assertEqual(self.call(PLAN, request)[0], 403)
        self.assertEqual(self.call(DRAFT, payload)[0], 403)
        self.assertFalse(self.app.ai_calls)
        self.assertFalse(self.store.review_drafts())

    def test_change_during_generation_discards_stale_text_for_both_sources(self):
        self.vote("303")
        rows = self.rows()
        for topic in ("202", "303"):
            payload = self.plan(rows[topic])

            def changed(*args, **kwargs):
                if topic == "202":
                    self.manual["resolutions"][1]["note"] = "补交演示。"
                else:
                    self.vote(topic, "拒绝", "需要再议", (A,))
                return "Obsolete draft", None

            with patch.object(server, "_call_ai", side_effect=changed) as model:
                self.assertEqual(self.call(DRAFT, payload)[0], 409)
                model.assert_called_once()
        self.assertFalse(self.store.review_drafts())

    def test_explicit_budget_confirmation_keeps_original_votes_and_checks_authority(self):
        self.vote("303", "通过", "建议 500 USD，保留火焰图", (A,))
        self.vote("303", "通过", "建议 400 USD，去掉火焰图", (B,))
        initial = self.rows()["303"]
        self.assertTrue(initial["confirmable"])
        self.assertFalse(initial["selectable"])
        request = dict(self.ref(initial), week=WEEK, decision="有条件通过", budget="400", note="仅调整预算。")
        original = self.store.meeting_opinions("303", WEEK)
        self.assertEqual(self.call(CONFIRM, request, csrf=False)[0], 403)
        with self.store.transaction() as db:
            db.execute("UPDATE users SET forum_username=? WHERE username='operator'", (A,))
        for url in (CONFIRM, SUGGEST):
            self.assertEqual(self.call(url, request)[0], 403)
        with self.store.transaction() as db:
            db.execute("UPDATE users SET forum_username=? WHERE username='operator'", (HOST,))
        self.assertEqual(self.call(CONFIRM, dict(request, budget=""))[0], 400)
        self.assertEqual(self.call(CONFIRM, dict(request, decision="拒绝", budget=""))[0], 400)
        status, reply = self.call(CONFIRM, request)
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["resolution"]["budget"], "400")
        self.assertEqual(self.call(CONFIRM, dict(request, budget="500"))[0], 409)
        current = self.rows()["303"]
        self.assertTrue(current["selectable"])
        self.assertEqual((current["key"], current["budget"], current["note"]), (initial["key"], "400", "仅调整预算。"))
        status, draft = self.app.confirmed_notice(self.plan(current), budget_only=True, scope="")
        self.assertEqual(status, 200, draft)
        self.app.assert_grant_notice(draft["content"], "400", "0.001171", "341,588")
        self.assertNotRegex(draft["content"].lower(), r"500 usd|火焰图|flame graph")
        self.assertEqual(self.store.meeting_opinions("303", WEEK), original)
        self.assertFalse(self.app.ai_calls)

    def test_suggestion_is_only_a_preview_and_checks_the_version_twice(self):
        self.vote("303", "通过", "请补充集成说明。")
        request = dict(self.ref(self.rows()["303"]), week=WEEK)
        with patch.object(server, "_call_ai", return_value=("请补充集成说明。", None)) as ai:
            self.assertEqual(self.call(SUGGEST, request), (200, {"text": "请补充集成说明。"}))
            ai.assert_called_once()
        self.assertFalse(self.rows()["303"]["selectable"])
        self.assertEqual(self.rows()["303"]["revision"], request["revision"])

        def voted(*args, **kwargs):
            self.vote("303", "待定", "新意见", (B,))
            return "旧建议", None

        with patch.object(server, "_call_ai", side_effect=voted) as ai:
            self.assertEqual(self.call(SUGGEST, request)[0], 409)
            self.assertEqual(self.call(SUGGEST, request)[0], 409)
            ai.assert_called_once()
        self.assertFalse(self.rows()["303"]["confirmable"])

    def test_legacy_pre_review_only_creates_a_round_on_explicit_confirmation(self):
        self.pre_reviews.return_value = [dict(week=WEEK, topic_id="505", title="Legacy")]
        self.vote("505", "拒绝", "材料不完整。")
        original = self.store.meeting_opinions("505", WEEK)
        row = self.rows()["505"]
        self.assertTrue(row["confirmable"])
        self.assertFalse(row["selectable"])
        query = "SELECT * FROM agenda_rounds WHERE topic_id='505'"
        self.assertFalse(self.store.query(query))
        payload = dict(self.ref(row), week=WEEK, decision="拒绝", note="材料不完整。")
        self.assertEqual(self.call(CONFIRM, dict(payload, decision="待定"))[0], 400)
        self.assertFalse(self.store.query(query))
        status, result = self.call(CONFIRM, payload)
        self.assertEqual(status, 200, result)
        self.assertTrue(self.rows()["505"]["selectable"])
        self.assertEqual(len(self.store.query(query)), 1)
        self.assertEqual(self.store.meeting_opinions("505", WEEK), original)
