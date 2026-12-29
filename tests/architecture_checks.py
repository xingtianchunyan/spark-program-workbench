"""Offline regression checks for Spark Program Workbench 2.40+, Python 3.11+.

Run from a trusted checkout using
    python -I -B tests/architecture_checks.py /path/to/workbench [--phase1]

Only spark_web Python modules and bundled persona templates are copied.
Each case gets a separate empty state directory. Forum and Notion are simulated.
PASS = invariant held, FAIL = invariant violated, ERROR = could not exercise it.
The synthetic data is discarded. A failing run returns a nonzero exit code.
This is an audit fixture, not a migration, repair tool or sandbox for untrusted code.
"""

from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

WEEK = "2026-12-23"
NOW = "2026-12-24T10:00:00+00:00"
ACTOR = {"role": "operator", "username": "synthetic", "forum_username": "synthetic"}


class Audit(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT)))
        self.data = self.tmp / "spark_task_data.json"
        self.tracking = self.tmp / "project_tracking.json"
        for module, key, value in [
            (legacy, "DATA_PATH", self.data), (storage, "DATA_PATH", self.data),
            (legacy, "CACHE_PATH", self.tmp / "board.json"),
            (project_tracking, "PROJECT_TRACKING_PATH", self.tracking),
            (server, "NOTION_TOKEN", ""), (server, "AUTO_NOTION", False),
            (legacy, "_MEETING_ITEMS", {"items": {}, "updated_at": ""}),
            (legacy, "ai_credentials", lambda: ("", "", "")),
            (server, "_meeting_week", lambda m: WEEK),
            (mcp_tools, "current", lambda: WEEK), (storage, "utcnow", lambda: NOW)
        ]:
            self.stack.enter_context(patch.object(module, key, value))
        self.db = storage.Store(self.tmp / "test.db")
        self.stack.enter_context(patch.object(server, "STORE", self.db))

    def manual(self):
        def item(name, n):
            return dict(project=name, decision="通过", budget="500", round="1",
                        note="original", main_post_url=f"https://talk.nervos.org/t/{n}", talk_url="")
        doc = dict(date=WEEK, title="Fixture", resolutions=[item("Alpha", 12345), item("Beta", 12346)])
        saved = server._write_meeting(ACTOR, deepcopy(doc))
        return doc, saved["id"], self.row()

    def row(self):
        rows = server._weekly_rows(dict(week=WEEK))[1].values()
        return next(r for r in rows if r["topic_id"] == "12345")

    def change(self, row, value):
        return server._edit_week_row(ACTOR, dict(week=WEEK, key=row["key"],
                                                  revision=row["revision"], budget=value))

    def test_01_stale_single_row_is_rejected(self):
        _, _, row = self.manual()
        self.change(row, "400")
        with self.assertRaises(storage.ReviewConflict):
            self.change(row, "490")
        self.assertEqual(self.row()["budget"], "400")

    def test_02_stale_whole_meeting_preserves_other_edit(self):
        old, mid, row = self.manual()
        self.change(row, "400")
        self.assertEqual(self.row()["budget"], "400")
        old["resolutions"][1]["note"] = "B edited Beta only"
        try:
            server._write_meeting(ACTOR, old, mid)
        except storage.ReviewConflict:
            pass
        self.assertEqual(self.row()["budget"], "400", "Saving Beta reverted Alpha's amount")

    def test_03_transaction_abort_leaves_original_decision(self):
        _, _, row = self.manual()
        with self.db.transaction() as conn:
            conn.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON meta
                         WHEN NEW.key LIKE 'minutes_saved:%'
                         BEGIN SELECT RAISE(ABORT,'fixture failure'); END;""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture failure"):
            self.change(row, "440")
        self.assertEqual(self.row()["budget"], "500", "A failed save still changed the source")

    def test_04_unreadable_meetings_are_not_overwritten(self):
        self.manual()
        damaged = self.data.read_bytes().rstrip()[:-1]
        self.data.write_bytes(damaged)
        try:
            legacy.add_whitelist([333], "pending")
        except (ValueError, storage.ReviewConflict):
            pass
        self.assertTrue(self.data.read_bytes() == damaged, "Malformed file silently replaced with defaults")

    def test_05_tracking_refuses_corrupt_source(self):
        self.tracking.write_text('{"projects":[', encoding="utf-8")
        with self.assertRaises(ValueError):
            project_tracking.load(for_update=True)

    def reviewed(self):
        topic = "123"
        with self.db.transaction() as conn:
            agenda_rounds.sync(conn, WEEK, {topic: dict(title="Alpha", bucket="pending",
                               latest_op_floor=1)}, [], "2026-12-24T08:00:00+00:00")
        for voter in ("hanssen", "zz_tovarishch"):
            self.db.save_meeting_opinion(topic, WEEK, voter, "拒绝", "拒绝")
        with self.db.transaction() as conn:
            weekly_minutes.confirm(conn, topic, WEEK, "xingtianchunyan",
                                   dict(decision="拒绝", note="暂不资助"), "2026-12-24T09:00:00+00:00")
            resolution = weekly_minutes.resolutions(conn, WEEK)[0]
        body = ("Thank you for submitting the Alpha proposal. Following careful review, "
                "the committee has decided to reject the proposed project at this time. "
                "We appreciate the work you have put into this proposal.")
        draft_id = self.db.save_review_draft(topic, "Alpha", "", "立项 · 拒绝", body,
                         basis={"meeting_id": "async-" + WEEK, "resolution": resolution},
                         replace_untouched=False, reply_week=WEEK)
        old = self.db.review_document(draft_id, "a")
        self.db.mark_review_draft(draft_id, "a", revision=old["revision"])
        return draft_id, body

    @staticmethod
    def reply(floor, body):
        return dict(id=100+floor, post_number=floor, username="reviewer", raw=body,
                    url=f"https://talk.nervos.org/t/123/{floor}", created_at="2026-12-24T10:05:00Z")

    def test_06_opposite_reply_must_not_close_round(self):
        draft_id, body = self.reviewed()
        post = self.reply(3, body.replace("reject", "approve"))
        result = publication.scan_publications(self.db, lambda _: {"id":123,"post_stream":{"posts":[post]}},
                                               {"reviewer"})
        self.assertEqual(result["failed_topics"], 0)
        with self.db.read_snapshot() as conn:
            row = mcp_weekly.rows(conn, week=WEEK)["items"][0]
            info = agenda_rounds.read(conn, "123", WEEK)
            closed = agenda_rounds.closed(conn, "123", WEEK, info)
        self.assertEqual((result["matched"], row["status"] == "已发布", closed), (0, False, False),
                         "Opposite wording was linked or closed the round")

    def test_07_revoke_must_check_the_previous_receipt(self):
        draft_id, body = self.reviewed()
        revision = self.db.review_document(draft_id, "a")["revision"]
        old = self.db.set_draft_publication(draft_id, revision, "a", self.reply(3, body))
        new = self.db.set_draft_publication(draft_id, old["revision"], "a", self.reply(4, body))
        self.assertEqual(new["published_floor"], 4)
        try:
            self.db.set_draft_publication(draft_id, old["revision"], "b", None)
        except storage.ReviewConflict:
            pass
        self.assertEqual(self.db.review_document(draft_id, "a")["published_floor"], 4,
                         "An old view of floor 3 revoked floor 4")

    def test_08_stale_delete_preserves_new_draft_and_history(self):
        args = ("345", "Beta", "", "")
        did = self.db.save_review_draft(*args, "first", replace_untouched=False, reply_week=WEEK)
        old = self.db.review_document(did, "a")
        self.db.save_review_draft(*args, "second version", replace_untouched=False, reply_week=WEEK,
            target_id=did, target_revision=old["revision"], target_round_token=old["round_token"])
        doc = self.db.review_document(did, "b")
        self.db.comment_on_review_draft(did, doc["revision"], 0, 4, "new comment", "b")
        self.db.mark_review_draft(did, "b", revision=doc["revision"])
        def counts():
            return [self.db.query("SELECT count(*) n FROM review_draft" + table + " WHERE " +
                                  ("id" if table == "s" else "draft_id") + "=?", (did,))[0]["n"]
                    for table in ("s", "_comments", "_reviews", "_versions")]
        before = counts()
        self.assertTrue(all(before))
        try:
            self.db.delete_review_draft(old["id"])
        except storage.ReviewConflict:
            pass
        self.assertEqual(counts(), before, "Stale ID deleted newer text, comments, reviews and history")

    def test_09_partial_scan_preserves_the_last_good_board(self):
        ids = [101, 102]
        def scan(numbers, errors):
            pending = [dict(id=i, title=f"Project {i}", url=f"https://talk.nervos.org/t/{i}",
                            posts_count=1) for i in numbers]
            return {"errors": errors, "classified": {"in_progress": [], "pending": pending,
                    "completion": [], "closure": [], "spark_program": {}}}
        with patch.object(server, "tracker_module") as tracker:
            tracker.return_value.fetch_nervos_talk_projects.side_effect = [
                scan(ids, []), scan([], ["tag timeout", "category timeout"])]
            self.assertEqual(server.refresh_board("scheduler")["status"], "ok")
            original = {p["id"] for p in legacy.timeline(legacy.load_cache())}
            self.assertEqual(original, set(ids))
            self.assertNotEqual(server.refresh_board("scheduler")["status"], "ok")
            self.assertEqual({p["id"] for p in legacy.timeline(legacy.load_cache())}, original,
                             "An incomplete scan replaced the entire board")

    def test_10_even_legacy_auto_enabled_cannot_authorize_notion_mutations(self):
        writes = []
        class FakeNotion:
            def __init__(self, *args): pass
            def retrieve_data_source(self, name): return {"properties":{"Title":{}}}
            def update_data_source(self, name, fields): writes.append(("schema", name))
            def query(self, name):
                if name != "ongoing_projects":
                    return []
                return [{"id":"pageGamma", "properties":{"Title":{"type":"title",
                         "title":[{"plain_text":"Gamma"}]}}}]
            def update_page(self, page, fields):
                writes.append(("page", page))
                return {"id":page, "properties":fields}
        sources = ["ongoing_projects", "fund_allocations", "completed_projects", "transactions"]
        workspace = dict(api_version="fixture", data_sources={k:k for k in sources},
               properties={k:{"title":"Title", "topic_id":"Topic ID", "proposal_url":"URL"} for k in sources},
               select_values={"completed":"Done", "shutdown":"Shutdown"})
        self.db.upsert_project("34567","Gamma","https://talk.nervos.org/t/34567","in_progress",1)
        self.db.set_meta("board_seeded_v1","1")
        with patch.multiple(server, WORKSPACE=workspace, NOTION_TOKEN="fake", AUTO_NOTION=True, NotionClient=FakeNotion), \
             patch.object(server, "tracker_module") as tracker:
            tracker.return_value.fetch_nervos_talk_projects.return_value = {
                "classified":{"pending":[], "in_progress":[], "spark_program":{}}, "errors":[]}
            result = server.refresh_board("scheduler")
            self.assertFalse(result["auto_notion"])
            self.assertEqual(writes, [], "Read-only refresh attempted to modify Notion")
            self.assertEqual(result["errors"], [])

    def test_11_same_day_update_must_be_present_before_verified(self):
        class FakeNotion:
            def __init__(self):
                self.pages, self.contents = [], {}
            def list_children(self, pid, recursive=False):
                return self.pages if pid == "root" else self.contents[pid]
            def create_child_page(self, pid, title, children):
                child = {"id":f"child{len(self.pages)}", "type":"child_page", "child_page":{"title":title}}
                self.pages.append(child)
                self.contents[child["id"]] = children
                return child
        client = FakeNotion()
        self.db.upsert_project("34567","Gamma","","in_progress",1)
        self.db.set_project_notion("34567","root")
        worker = workflows.NotionAutomation(client, self.db, {"properties":{},"data_sources":{},"select_values":{}})
        def sync(n, content):
            return worker.execute_weekly_update(dict(topic_id="34567", project_name="Gamma", date=WEEK,
                        progress=content, post_number=n, update_key=f"posts-{n}-{n}",
                        source_url=f"https://talk.nervos.org/t/34567/{n}"))
        self.assertEqual(sync(2, "Milestone A")["status"], "verified")
        try:
            sync(3, "Milestone B")
        except workflows.NotionConflict:
            pass
        verified = self.db.query("SELECT idempotency_key FROM sync_jobs WHERE status='verified'")
        cursor = self.db.query("SELECT last_forum_post_number AS pos FROM projects WHERE topic_id='34567'")[0]["pos"]
        self.assertTrue("Milestone B" in str(client.contents) or (len(verified) == 1 and cursor == 2),
                        "Missing second update was marked verified or advanced the cursor")

    def test_12_async_vote_must_not_revert_a_newer_choice(self):
        topic, user = "123", "hanssen"
        with self.db.transaction() as conn:
            agenda_rounds.sync(conn, WEEK, {topic: dict(title="Alpha", bucket="pending",
                               latest_op_floor=1)}, [], NOW)
        self.db.save_meeting_opinion(topic, WEEK, user, "待定", "first")
        current = self.db.agenda_context(topic, WEEK)
        form = {"number":current["number"],
                "material":review_calendar.opinion_material(current, topic, WEEK, user, current["items"])}
        def submit(vote, note):
            def guard(conn):
                review_calendar.validate_target(conn, topic, WEEK, WEEK, form, NOW, member=user)
            self.db.save_meeting_opinion(topic, WEEK, user, vote, note, round_number=form["number"], guard=guard)
        submit("通过", "later decision")
        try:
            submit("待定", "older tab adds a note")
        except storage.ReviewConflict:
            pass
        row = self.db.query("SELECT decision FROM meeting_opinions WHERE topic_id=? AND username=?", (topic,user))
        self.assertEqual(row[0]["decision"], "通过", "An older note reverted the newer vote")


if __name__ == "__main__":
    first = sys.argv[2:] == ["--phase1"]
    if not first and len(sys.argv) != 2:
        raise SystemExit("Usage: python -I -B tests/architecture_checks.py /path/to/workbench [--phase1]")
    source = Path(sys.argv[1]).resolve() / "spark_web"
    if not (source / "server.py").is_file():
        raise SystemExit("Expected a trusted workbench source root containing spark_web/server.py")
    with tempfile.TemporaryDirectory(prefix="spark-audit-") as tmp:
        ROOT = Path(tmp).resolve()
        package = ROOT / "spark_web"
        package.mkdir()
        for path in source.glob("*.py"):
            if not path.is_symlink():
                shutil.copyfile(path, package / path.name)
        (package / "personas").mkdir()
        for path in (source / "personas").glob("*.md"):
            if not path.is_symlink():
                shutil.copyfile(path, package / "personas" / path.name)
        fake_config = {"select_values":{"completed":"Done", "shutdown":"Shutdown"}}
        (ROOT / "notion_workspace.json").write_text(json.dumps(fake_config), encoding="utf-8")
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(ROOT))
        def offline(event, args):
            if event in ("socket.connect","socket.bind","socket.getaddrinfo","subprocess.Popen"):
                raise RuntimeError(f"External operation blocked in offline fixture: {event}")
        sys.addaudithook(offline)
        env = {k: os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP","HOME","USERPROFILE","LANG")
               if k in os.environ}
        with patch.dict(os.environ, {**env, "SPARK_DATA_DIR":str(ROOT)}, clear=True):
            # The entire isolated process uses fake_config above and denies all network access.
            from spark_web import config
            config.NOTION_ENABLED = True
            from spark_web import (server, storage, legacy, weekly_minutes, review_calendar,
                    agenda_rounds, project_tracking, mcp_tools, mcp_weekly, workflows,
                    review_publication as publication)
            print(f"Offline workbench checks | v{config.BUILD_VERSION}", flush=True)
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(Audit)
            if first:
                suite = unittest.TestSuite(t for t in suite if not t._testMethodName.startswith(("test_09_", "test_11_")))
            result = unittest.TextTestRunner(verbosity=2).run(suite)
            raise SystemExit(2 if result.errors else int(not result.wasSuccessful()))
