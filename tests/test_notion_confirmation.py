"""Offline stale-preview and authority checks at the actual endpoint boundary."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from spark_web import server, notion_confirmation as gate
from spark_web.notion import prop_text
import test_workflows as fixtures


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.WorkflowTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        self.runner, self.db, self.remote = case.auto, case.store, case.fake
        self.payload = case.payload()
        self.key = self.db.queue_job("90001", "in_progress", self.payload)
        self.db.set_job_status(self.key, "ready")
        api = patch.multiple(server, STORE=self.db, automation=Mock(return_value=self.runner),
                             NOTION_TOKEN="offline", chain_rpc=Mock(), AUTO_NOTION=True,
                             fetch_topic=Mock(side_effect=AssertionError("offline")))
        api.start()
        self.addCleanup(api.stop)

    def request(self, path, data=None, *, status=200, **identity):
        session = dict(username="member", role="operator", csrf_token="first")
        session.update(identity)
        handler = Mock(path="/api/" + path)
        handler.require_auth.return_value = handler._session.return_value = session
        handler.body_json.return_value = data
        if data is None:
            server.Handler._get(handler)
        else:
            server.Handler.do_POST(handler)
        actual, result = handler.json.call_args.args
        self.assertEqual(actual, status, result)
        return result

    def plan(self, **identity):
        return self.request("notion/plan", dict(workflow="new-project", payload=self.payload,
                                                selected=self.key), **identity)

    def test_scheduler_manual_and_timeline_do_not_write_or_replay_old_jobs(self):
        self.db.set_meta("board_seeded_v1", "1")
        self.db.set_step(self.key, "project_list", "failed", [], "old interrupted operation")
        original = self.db.query("SELECT * FROM sync_jobs WHERE topic_id='90001'")
        posts = [dict(id=90001, title="Example", posts_count=0),
                 dict(id=90002, title="Fresh", posts_count=1)]
        board = dict(classified=dict(in_progress=posts, spark_program={}), all_posts={}, errors=[])
        tracker = Mock()
        tracker.fetch_nervos_talk_projects.return_value = board
        topic = dict(id=90002, post_stream=dict(posts=[dict(post_number=1)]))
        with patch.object(server, "tracker_module", return_value=tracker), \
             patch.object(server, "fetch_topic", return_value=topic), \
             patch.object(server, "extract_new_project", return_value=dict(self.payload, topic_id="90002")), \
             patch.object(server.legacy, "publish_board", return_value=board), \
             patch.object(server.forum_refresh, "schedule", return_value={"eligible": True}):
            scheduled = server.refresh_board("scheduler", scheduled=True)
            manual = server.refresh_board("member")
            timeline = server.refresh_board("member", timeline_only=True)
        for result in [scheduled, manual, timeline]:
            self.assertEqual(result["status"], "ok", result)
            self.assertFalse(result["auto_notion"])
        self.assertEqual(scheduled["new_projects"], ["90002"])
        self.assertFalse(manual["new_projects"])
        self.assertEqual(self.db.query("SELECT * FROM sync_jobs WHERE topic_id='90001'"), original)
        self.assertEqual(self.db.query("SELECT status FROM sync_jobs WHERE topic_id='90002'"),
                         [dict(status="ready")])
        server.automation.assert_not_called()
        self.assertFalse(self.remote.pages)

    def test_old_auto_toggle_and_implicit_cell_edit_are_refused(self):
        with patch("spark_web.setup.write_env") as write:
            self.request("settings/local", dict(auto_notion=True), status=400)
            write.assert_not_called()
        self.request("notion/preview-edit", dict(value="new"), status=400)
        self.request("notion/preview-edit", dict(confirm=True), status=403, role="viewer")
        server.automation.assert_not_called()

    def test_new_project_requires_same_user_session_exact_job_and_explicit_confirmation(self):
        self.plan(role="viewer", status=403)
        self.request("notion/new-project", self.payload, status=400)
        self.request("notion/plan", dict(workflow="new-project", selected=self.key,
                                        payload=dict(self.payload, topic_id="90123")), status=409)
        snapshot = self.plan()
        self.assertEqual(snapshot["original"], self.payload)
        self.assertEqual(snapshot["key"], self.key)
        self.assertEqual(snapshot["targets"]["transactions"]["0xabc"]["action"], "新增交易")
        approved = dict(snapshot, confirm=True)
        self.request("notion/new-project", snapshot, status=400)
        self.request("notion/new-project", approved, status=403, role="viewer")
        self.request("notion/new-project", approved, status=409, username="other")
        self.request("notion/new-project", approved, status=409, csrf_token="replacement")
        self.request("notion/completion", approved, status=409)
        self.assertFalse(self.remote.pages)
        result = self.request("notion/new-project", approved)
        self.assertEqual(result["status"], "verified")
        self.request("notion/new-project", approved, status=409)
        self.plan(status=409)
        self.assertEqual(self.remote.counter, 3)

    def test_stale_payload_job_busy_and_expired_ticket_are_refused_without_writes(self):
        with patch.object(gate, "_TTL", -1):
            expired = self.plan()
        self.request("notion/new-project", dict(expired, confirm=True), status=409)
        forged = dict(self.plan(), confirm=True, payload=dict(self.payload, allocated_amount="123 CKB"))
        self.request("notion/new-project", forged, status=409)
        ready = dict(self.plan(), confirm=True)
        with gate.exclusive(self.db):
            self.request("notion/new-project", ready, status=409)
        self.request("notion/new-project", ready, status=409)
        stale = dict(self.plan(), confirm=True)
        self.db.set_job_payload(self.key, dict(self.payload, team="someone else"))
        self.request("notion/new-project", stale, status=409)
        self.db.set_job_status(self.key, "ignored")
        self.plan(status=409)
        self.assertFalse(self.remote.pages)

    def test_completion_rechecks_remote_values_and_preserves_manual_edits(self):
        self.runner.execute_new_project(self.payload)
        completion = dict(self.payload, completion_date="2026-02-27", funding_amount="700 CKB",
                          deliverables=["https://github.com/x/y/releases/v1"],
                          final_evaluation="Accepted", status="已完成 / Completed")
        key = self.db.queue_job("90001", "completion", completion)
        data = dict(workflow="completion", payload=completion, selected=key)
        before = deepcopy(self.remote.pages)
        plan = self.request("notion/plan", data)
        self.assertEqual(self.remote.pages, before)
        old = plan["targets"]["ongoing_projects"]
        self.remote.update_page(old["id"], {self.runner.props["ongoing_projects"]["team"]: prop_text("new")})
        changed = deepcopy(self.remote.pages)
        self.request("notion/completion", dict(plan, confirm=True), status=409)
        self.assertEqual(self.remote.pages, changed)
        plan = self.request("notion/plan", data)
        self.assertEqual(plan["effective"]["team"], "new")
        result = self.request("notion/completion", dict(plan, confirm=True))
        self.assertIn(result["completed_page_id"], self.remote.pages)

    def test_inspection_read_only_and_repair_requires_unchanged_snapshot(self):
        self.remote.retrieve_data_source = Mock(return_value={"properties": {}})
        self.remote.update_data_source = Mock(wraps=self.remote.update_data_source)
        self.request("notion/inspect", {}, status=403, role="viewer")
        self.request("notion/reconcile", {}, status=400)
        plan = self.request("notion/inspect", {})
        self.assertTrue(plan["missing_columns"])
        name = plan["missing_columns"]["ongoing_projects"][0]
        self.remote.retrieve_data_source.return_value["properties"][name] = {}
        self.request("notion/reconcile", dict(ticket=plan["ticket"], confirm=True), status=409)
        self.remote.update_data_source.assert_not_called()
        fresh = self.request("notion/inspect", {})
        self.remote.update_data_source.assert_not_called()
        self.request("notion/reconcile", dict(ticket=fresh["ticket"], confirm=True))
        self.remote.update_data_source.assert_called()
        self.assertFalse(self.remote.pages)

    def test_main_chain_confirmation_never_widens_to_all_or_changed_amounts(self):
        row = dict(tx_hash="first", amount="10")
        with patch.multiple(server.chain, scan_main=Mock(side_effect=lambda *a, **k:dict(missing=[dict(row)])),
                            cached_main=Mock(return_value={}), main_records_for_apply=Mock(return_value=[]),
                            apply_main=Mock(return_value=dict(created=[], updated=[], preserved=[], errors=[]))):
            self.assertNotIn("ticket", self.request("chain/scan-main?cached=1"))
            self.assertNotIn("ticket", self.request("chain/scan-main", role="viewer"))
            def preview():
                return dict(ticket=self.request("chain/scan-main")["ticket"], confirm=True)
            self.request("chain/apply-main", dict(preview(), only=[]), status=400)
            self.request("chain/apply-main", dict(preview(), only=["other"]), status=409)
            plan = preview()
            row["amount"] = "99"
            self.request("chain/apply-main", dict(plan, only=["first"]), status=409)
            server.chain.apply_main.assert_not_called()
            self.request("chain/apply-main", dict(preview(), only=["first"]))
            self.assertEqual(server.chain.apply_main.call_args.kwargs["only"], ["first"])

    def test_multisig_expansion_requires_a_fresh_preview(self):
        rows = [dict(tx_hash="first")]
        with patch.multiple(server.chain, scan_multisig=Mock(return_value=[dict(rows=rows)]),
                            cached_multisig=Mock(return_value={}),
                            apply_multisig=Mock(return_value=dict(written=[], errors=[]))):
            ticket = self.request("chain/scan-multisig")["ticket"]
            rows.append(dict(tx_hash="extra"))
            self.request("chain/apply-multisig", dict(ticket=ticket, confirm=True), status=409)
            server.chain.apply_multisig.assert_not_called()
            ticket = self.request("chain/scan-multisig")["ticket"]
            self.request("chain/apply-multisig", dict(ticket=ticket, confirm=True))
            server.chain.apply_multisig.assert_called_once()

    def test_cell_ticket_is_bound_to_original_html_schema_row_new_value_and_session(self):
        root = self.db.path.parent
        with patch.object(server, "ROOT", root):
            error = self.request("notion/preview-edit-plan", {}, status=404)
            self.assertEqual(error["error"], "未配置预览页面")
        (root / "notion_preview.json").write_text('{"tabs":[{"key":"demo"}]}')
        old = '<a href="https://example.test" target="_blank">A &amp; B</a>'
        column = dict(key="c1", name="项目", type="text")
        row = dict(_row_id="r1", c1=old)
        table = dict(title="测试表", columns=[column], rows=[row, dict(row, _row_id="r2")])
        req = dict(key="demo", row_id="r1", column_key="c1", column="项目",
                   column_type="text", old=old, value="新值")
        def preview(**changes):
            return self.request("notion/preview-edit-plan", dict(req, **changes))
        def write(plan, status=409, identity=None, **changes):
            return self.request("notion/preview-edit", dict(dict(req, ticket=plan["ticket"], confirm=True),
                                                           **changes), status=status, **(identity or {}))
        with patch.object(server, "ROOT", root), \
             patch.object(server.notion_preview, "table_json", return_value=table) as read, \
             patch.object(server.notion_preview, "edit_cell") as edit:
            self.request("notion/preview-edit", dict(req, confirm=True), status=400)
            self.request("notion/preview-edit-plan", req, status=403, role="viewer")
            read.assert_not_called()
            for change in [dict(row_id="ghost"), dict(column_key="ghost"), dict(old="A & B"),
                           dict(column_type="title"), dict(column="其他")]:
                self.request("notion/preview-edit-plan", dict(req, **change), status=409)
            column["type"] = "formula"
            self.request("notion/preview-edit-plan", dict(req, column_type="formula"), status=400)
            column["type"] = "text"
            plan = preview()
            self.assertEqual(plan["old"], old)
            self.assertEqual(plan["proposed"], {"项目":{"rich_text":[{"text":{"content":"新值"}}]}})
            write(plan, identity=dict(username="other"))
            write(plan, identity=dict(csrf_token="new"))
            write(plan, row_id="r2")
            write(preview(), value="篡改")
            with patch.object(gate, "_TTL", -1):
                expired = preview()
            write(expired)
            stale = preview()
            row["c1"] = "另一位委员已修改"
            write(stale)
            row["c1"] = old
            fresh = preview()
            edit.assert_not_called()
            write(fresh, status=200)
            write(fresh)
            edit.assert_called_once_with(self.remote, "r1", {"name": "项目", "type": "text"}, "新值")
            self.assertTrue(all(c.kwargs["refresh"] for c in read.call_args_list))
