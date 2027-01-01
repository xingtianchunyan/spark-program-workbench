"""CellCat and Tranfr public captures. Sessions, wallets and actions are local."""
import importlib.util
import json
import unittest
from unittest.mock import patch

import test_cellcat_replay as cell
import test_lifecycle_replay as replay
import test_matters_replay as matters
from spark_web import live_meeting, mcp_access as auth, mcp_tools, review_focus


class FocusReplay(unittest.TestCase):
    def setUp(self):
        run = replay.LifecycleReplay()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.f, self.m = run.f, run.m
        self.store = self.f.store
        self.enterContext(patch.object(mcp_tools, "utcnow", side_effect=lambda: self.f.when))
        self.tools = {}
        mcp_tools.register_tools(lambda fn: self.tools.setdefault(fn.__name__, fn))
        self.bindings = {f"test-wallet-{n}": member for n, member in enumerate(self.f.sessions)}
        self.tokens = {}
        for address, member in self.bindings.items():
            user, = self.store.query("SELECT username,forum_username FROM users WHERE forum_username=?", (member,))
            token = auth.manage(self.store, dict(user, auth_method="wallet"), address, self.bindings,
                                dict(action="create", prepare=False))
            self.tokens[member] = token["token"]
        self.assertEqual(len(set(self.tokens.values())), 4)

    def query(self, member, tool="get_review_focus", **args):
        with self.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            grant, _, _ = auth.lookup(conn, self.tokens[member], "access", self.bindings)
            self.assertFalse(grant["prepare"])
            result = self.tools[tool](conn, grant, topic_id=self.m.topic, **args)
            self.assertEqual(conn.total_changes, 0)
            return mcp_tools.clean(result)

    def test_four_delegations_use_the_current_material_without_changing_votes(self):
        self.f.old_vote()
        old = self.query(cell.ZZ)
        self.assertEqual((old["week"], old["basis_floor"]), (cell.WEEK, 20))
        self.f.when = "2026-12-29T09:10:00+00:00"
        self.f.call(cell.HOST, cell.REFRESH, cell.SUBJECT)
        before = self.f.view(cell.ZZ)
        with self.assertRaisesRegex(ValueError, "变化"):
            self.query(cell.ZZ, version=old["version"])
        for member in self.tokens:
            focus = self.query(member, week="2026-12-29", floor=23)
            with self.store.read_snapshot() as conn:
                shared = review_focus.locate(conn, cell.TOPIC, cell.WEEK, member=member, floor=23)
            self.assertEqual(focus, shared)
            self.assertEqual((focus["schema"], focus["topic_id"], focus["floor"]),
                             ("spark.review.focus.v1", cell.TOPIC, 23))
            self.assertEqual(focus["role"], "liaison" if member == cell.HOST else "voter")
            self.assertEqual(focus["can_vote"], member != cell.HOST)
            self.assertEqual(focus["version"], self.query(member, floor=23, version=focus["version"])["version"])
            self.assertNotIn(cell.NOTE, str(focus))
            self.assertNotIn(self.tokens[member], str(focus))
        self.assertEqual(self.f.view(cell.ZZ)["period_reviews"], before["period_reviews"])
        self.assertEqual(self.f.fetch.call_count, 1)
        self.assertFalse(self.store.query("SELECT * FROM ai_proposals"))

    def test_same_floor_edit_changes_locator_without_disclosing_text(self):
        self.f.when = "2026-12-29T07:00:00+00:00"
        self.f.call(cell.HOST, cell.REFRESH, cell.SUBJECT)
        before = self.query(cell.HANS, floor=23)
        post = self.f.topic["post_stream"]["posts"][-1]
        self.f.when = "2026-12-29T08:00:00+00:00"
        post["updated_at"] = self.f.when
        post["cooked"] += "<p>模拟修改验收范围，尚待重新核对。</p>"
        self.m.act(cell.YIXIU, "discover", self.m.view(cell.YIXIU)["matters"])
        with self.assertRaisesRegex(ValueError, "变化"):
            self.query(cell.HANS, floor=23, version=before["version"])
        latest = self.query(cell.HANS, floor=23)
        self.assertEqual(latest["floor"], before["floor"])
        self.assertNotEqual(latest["version"], before["version"])
        self.assertNotIn("模拟修改", str(latest))

    def test_separate_subjects_and_versions_do_not_change_legacy_read_contracts(self):
        self.m.load_tranfr()
        member = cell.YIXIU
        current = self.m.view(member)["matters"]
        if not any(r["kind"] == "final" and int(r["floor"]) == 30 for r in current["items"]):
            self.m.act(member, "propose", current, kind="final", floor=30)
        project = self.query(member, "get_project")
        focus = self.query(member)
        payment, = [s for s in focus["subjects"] if s["kind"] == "payment" and s["floor"] == 30]
        delivery, = [s for s in focus["subjects"] if s["kind"] == "final" and s["floor"] == 30]
        picked = self.query(member, subject=payment["id"], floor=30)
        second = self.query(member, subject=delivery["id"])
        self.assertEqual((picked["floor"], picked["subject"]), (30, payment["id"]))
        self.assertEqual((second["floor"], second["subject"]), (30, delivery["id"]))
        self.assertNotEqual(second["version"], picked["version"])
        with self.assertRaises(ValueError):
            self.query(member, subject=payment["id"], floor=25)
        with self.assertRaises(ValueError):
            self.query(member, subject=delivery["id"], version=picked["version"])
        with self.assertRaises(ValueError):
            self.query(member, version=project["version"])
        self.assertEqual(self.query(member, "get_project"), project)
        self.assertFalse(self.store.query("SELECT * FROM ai_proposals"))

    def test_host_progress_is_visible_but_does_not_change_a_personal_target(self):
        self.m.load_tranfr()
        personal = self.query(cell.ZZ, floor=25)
        opened = live_meeting.action(self.store, cell.HOST, cell.WEEK,
                                     dict(action="start", topics=[cell.TOPIC, matters.TRANFR]))
        self.assertEqual(opened["current"]["topic_id"], cell.TOPIC)
        original = self.store.query("SELECT * FROM live_meeting")
        for member in self.tokens:
            selected = self.query(member, floor=25, version=personal["version"])
            self.assertEqual((selected["topic_id"], selected["floor"]), (matters.TRANFR, 25))
            self.assertEqual(selected["meeting"]["topic_id"], cell.TOPIC)
            self.assertEqual(selected["meeting"]["host"], cell.HOST)
            self.assertNotIn(opened["session_id"], str(selected))
            self.assertNotIn(opened["token"], str(selected))
        self.assertEqual(self.store.query("SELECT * FROM live_meeting"), original)
        self.assertFalse(self.store.query("SELECT * FROM live_meeting_busy"))

    def test_reject_unknown_target_bad_locator_and_unbound_member(self):
        with self.store.read_snapshot() as conn:
            tool = self.tools["get_review_focus"]
            with self.assertRaises(PermissionError):
                tool(conn, dict(member="visitor"), cell.TOPIC)
            grant, _, _ = auth.lookup(conn, self.tokens[cell.HANS], "access", self.bindings)
            with self.assertRaises(PermissionError):
                tool(conn, dict(grant, member=cell.ZZ), cell.TOPIC)
            for args in (dict(floor=True), dict(floor=0), dict(week="yesterday"), dict(version="bad"),
                         dict(subject="not-a-subject")):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    tool(conn, grant, cell.TOPIC, **args)
            with self.assertRaises(ValueError):
                tool(conn, grant, "999999")
        del self.bindings[next(k for k in self.bindings if self.bindings[k] == cell.HANS)]
        with self.assertRaises(PermissionError):
            self.query(cell.HANS)

    def test_role_downgrade_blocks_only_new_tool_even_with_existing_read_grant(self):
        member = cell.HANS
        path = f"/api/meeting-items/focus?topic_id={cell.TOPIC}&week={cell.WEEK}"
        self.assertEqual(self.f.call(member, path), self.query(member))
        original = self.query(member, "list_topic_posts")
        with self.store.transaction() as conn:
            conn.execute("UPDATE users SET role='viewer' WHERE forum_username=?", (member,))
        self.f.call(member, path, code=403)
        with self.assertRaises(PermissionError):
            self.query(member)
        self.assertEqual(self.query(member, "list_topic_posts"), original)
        self.assertTrue(self.query(cell.ZZ)["can_vote"])

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Railway SDK only")
    def test_read_grants_over_local_mcp_transport(self):
        from starlette.testclient import TestClient
        from spark_web.mcp_service import make_app
        origin = "https://test.example"
        with TestClient(make_app(self.store, origin, self.bindings), base_url=origin) as client:
            def read(token, floor):
                args = dict(topic_id=cell.TOPIC, week=cell.WEEK, floor=floor)
                result = client.post("/mcp", headers={"Authorization": "Bearer "+token,
                                     "Accept": "application/json, text/event-stream"},
                                     json=dict(jsonrpc="2.0", id=1, method="tools/call",
                                               params=dict(name="get_review_focus", arguments=args)))
                return result.json()["result"]
            self.assertTrue(read(self.tokens[cell.ZZ], True)["isError"])
            for member, token in self.tokens.items():
                reply = read(token, 20)
                self.assertFalse(reply.get("isError"))
                self.assertEqual(json.loads(reply["content"][0]["text"]), self.query(member, floor=20))
        self.assertFalse(self.store.query("SELECT * FROM ai_proposals"))
