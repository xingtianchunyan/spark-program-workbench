"""Published terminal decisions outrank the saved scene in live reply projections."""
import unittest
from unittest.mock import patch

import test_committee_payment_followup as panel
import test_execution_funds as funds
from test_review_requests import observe, post
from spark_web import agenda_rounds, config, execution_context, mcp_tools, review_calendar, server


TOPIC = "11041"
DECISION = "部分通过并结项"


class TerminalFollowup(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = panel.PaymentFollowup()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.store, self.week = fixture.store, fixture.panel.week
        self.enterContext(patch.object(mcp_tools, "utcnow", return_value=server.utcnow()))
        self.resolution = funds.record(
            main_post_url=TOPIC, note="完成核心交付，结项。", decision=DECISION, review_scene="final",
            budget="20%", milestone_id="", payout_ckb="40000", request_floor="19")
        # Synthetic transcript with a final request, a publication and a courtesy reply.
        card = dict(post_id=TOPIC, title="示例", latest_op_floor=26, latest_op_content="谢谢！",
                    body_hash="body", latest_hash="26")
        cache = fixture.panel.f.cached
        cache.update(items={"in_progress": [card]},
                     applicant_updates={TOPIC: dict(card, bucket="in_progress")})
        source = dict(observe(post(1, "示例提案"), post(19, "请对项目进行最终验收并发放尾款。"),
                              post(24, "委员会回复。", committee=True, reply=19), post(26, "谢谢！")),
                      observed="2026-12-18")
        with patch.object(server.legacy, "execution_snapshot", return_value={TOPIC: (card, source)}):
            server._sync_agenda(cache)

    def publish(self, week):
        draft = self.store.save_review_draft(TOPIC, "示例", "", "reply", "PRIVATE_BODY",
                                             basis={"resolution": self.resolution}, reply_week=week)
        reviewed = self.store.mark_review_draft(draft, "operator")
        self.store.set_draft_publication(draft, reviewed["revision"], "operator", dict(
            id=10024, post_number=24, url="https://talk.nervos.org/t/11041/24", created_at="2026-12-17T00:24:00Z"))

    def scene(self, **changes):
        with self.store.transaction() as conn:
            info = agenda_rounds.read(conn, TOPIC, self.week)
            agenda_rounds.write(conn, TOPIC, self.week, dict(info, **changes))

    def record(self):
        return next(r for r in server._records()["records"] if r["topic_id"] == TOPIC and r["week"] == self.week)

    def test_fixed_scene_does_not_reopen_terminal_reply_in_web_contract_mcp_or_records(self):
        self.scene(execution_scene="final")
        self.publish(self.week)
        before = self.fixture.snapshot()
        tools = {}
        mcp_tools.register_tools(lambda fn: tools.setdefault(fn.__name__, fn))
        grant = dict(owner="host", member="xingtianchunyan", prepare=False)
        with self.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            project = tools["get_project"](conn, grant, TOPIC)
        self.assertFalse(project["on_agenda"])
        web = self.fixture.read("/api/committee-tasks/detail?topic_id=" + TOPIC)
        api = self.fixture.read(panel.DETAIL + TOPIC)
        self.assertTrue(web["execution"]["terminal"])
        for name, item in (("MCP", project), ("web", web), ("v1", api), ("records", self.record())):
            with self.subTest(source=name):
                view = item["execution"]
                self.assertEqual(view["scene"], "final")
                self.assertEqual(view["reason"], "此前已发布 · " + DECISION)
                self.assertFalse(view["needs_reply"])
                self.assertFalse(view["waiting"] or view["request_floor"])
        self.assertEqual(self.fixture.snapshot(), before)

    def test_prior_publication_and_current_note_keep_payment_and_review_separate(self):
        self.publish(review_calendar.earlier(self.week))
        self.store.save_meeting_opinion(TOPIC, self.week, "hanssen", None, "只作备注")
        row = self.record()
        self.assertTrue(row["execution"]["terminal"] and row["opinions"])
        self.assertFalse(row.get("needs_reply") or row.get("followup_required"))
        self.assertNotIn("核对并回复申请人", row["tasks"])
        self.fixture.panel.f.app.data["meetings"] = [
            dict(id="offline", date=self.week, resolutions=[self.resolution])]
        tasks = self.record()["tasks"]
        self.assertIn("跟进付款并核对交易", tasks)
        self.assertIn("核对结项记录及 Notion" if config.NOTION_ENABLED else "核对结项记录", tasks)
        draft = self.store.save_review_draft(TOPIC, "示例", "", "reply", "付款确认", reply_week=self.week,
                                             replace_untouched=False)
        reviews = self.fixture.read(panel.HOME)["tasks"]["review"]
        self.assertIn(draft, [d["draft_id"] for d in reviews])

    def test_current_detail_routed_to_closed_week_keeps_round_but_does_not_reopen_request(self):
        self.scene(execution_scene="final", number=4)
        self.publish(self.week)
        self.scene(handled_posts=[])
        current = "2026-12-23"
        with self.store.transaction() as conn:
            key = "execution_history:" + TOPIC
            review_calendar.put(conn, key, dict(review_calendar.get(conn, key), week=current))
            owner = agenda_rounds.read(conn, TOPIC, self.week)
            agenda_rounds.write(conn, TOPIC, current, dict(owner, number=5))
        route = {TOPIC: dict(week=self.week, number=4, reconciled=True)}
        self.enterContext(patch.object(server, "_meeting_week", return_value=current))
        self.enterContext(patch.object(review_calendar, "input_routes", return_value=route))
        self.enterContext(patch.object(review_calendar, "routes", return_value=route))
        before = self.fixture.snapshot()
        web = self.fixture.read("/api/committee-tasks/detail?topic_id=" + TOPIC)
        api = self.fixture.read(panel.DETAIL + TOPIC)
        self.assertEqual((api["material_week"], api["week"], api["round_number"]), (current, self.week, 4))
        self.assertTrue(api["closed"])
        for row in (web, api, self.record()):
            self.assertFalse(row["execution"]["needs_reply"])
            self.assertFalse(row["execution"]["request_floor"])
            self.assertEqual(row["execution"]["reason"], "此前已发布 · " + DECISION)
        with self.store.read_snapshot() as conn:
            archived = execution_context.describe(conn, TOPIC, self.week)
            self.assertEqual(archived["request_floor"], "19")
            self.assertTrue(archived["needs_reply"])
        self.assertEqual(self.fixture.snapshot(), before)
        # An explicitly reopened round still has its own editable scene.
        with self.store.read_snapshot() as conn:
            handled = agenda_rounds.publications(conn, TOPIC, self.week)
        self.scene(handled_posts=handled, execution_override="milestone")
        reopened = self.fixture.read(panel.DETAIL + TOPIC)
        self.assertFalse(reopened["closed"])
        self.assertTrue(reopened["execution"]["needs_reply"])

    def test_nonterminal_manual_override_still_applies(self):
        self.scene(execution_override="progress")
        with self.store.read_snapshot() as conn:
            view = execution_context.describe(conn, TOPIC, self.week)
        self.assertEqual(view["suggested_scene"], "final")
        self.assertFalse(view["needs_reply"])
        self.scene(execution_override="milestone")
        with self.store.read_snapshot() as conn:
            view = execution_context.describe(conn, TOPIC, self.week)
        self.assertNotEqual(view["suggested_scene"], "milestone")
        self.assertTrue(view["manual"] and view["needs_reply"])
        self.publish(self.week)
        with self.store.read_snapshot() as conn:
            view = execution_context.describe(conn, TOPIC, self.week)
        self.assertEqual(view["scene"], "milestone")
        self.assertTrue(view["terminal"] and view["manual"])
        self.assertFalse(view["needs_reply"])
