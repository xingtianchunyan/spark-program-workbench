"""Public read paths, isolated SQLite, no model, network or external writers."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import data_export, forum, legacy, mcp_access, mcp_history, mcp_tools, server
from spark_web.storage import Store
import test_committee_mcp as fixture


def post(floor, author="Alice", content="", **kw):
    return dict(post_number=floor, username=author, cooked=content or "楼层%d" % floor,
                created_at="2026-12-24T08:00:00Z", **kw)


class History(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.CommitteeTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.store = f.store
        self.board = dict(classified=dict(pending=[dict(id=101, title="First Spark", url="https://talk.nervos.org/t/101")]))
        legacy.load_cache.return_value = self.board
        self.enterContext(patch.multiple(legacy, _MEETING_ITEMS={}, _APPLICANT_SNAPSHOT={},
                                        _TOPIC_SNAPSHOT=(None, {}), _EXECUTION_SNAPSHOT=(None, {})))
        self.enterContext(patch.object(legacy.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server, "STORE", self.store))
        self.enterContext(patch.object(mcp_access, "enabled", return_value=True))
        self.enterContext(patch.object(legacy, "fetch_topic", side_effect=AssertionError("offline")))
        self.posts = [post(1), post(2, "hanssen"), post(3, "Other"), *[post(i) for i in range(4, 37)]]
        self.readonly = f.web("create", prepare=False)["token"]

    def invoke(self, name, **kwargs):
        with self.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            grant, _, _ = mcp_access.lookup(conn, self.readonly, "access", self.f.bindings)
            val = mcp_tools.clean(self.f.tools[name](conn, grant, **kwargs))
            self.assertEqual(conn.total_changes, 0)
            return val

    def refresh(self):
        with patch.object(legacy, "fetch_topic_posts", return_value=self.posts):
            return legacy.meeting_items_refresh(on_ready=server._sync_agenda)

    def read(self, floor=1, **args):
        return self.invoke("read_topic_post", topic_id="101", floor=floor, **args)

    def index(self, **args):
        return self.invoke("list_topic_posts", topic_id="101", **args)

    def test_public_history_not_only_latest_five_and_not_on_agenda_wire(self):
        self.posts[3]["cooked"] = "EARLY_APPLICANT_EVIDENCE"
        self.posts[2].update(cooked="OTHER_PUBLIC_REPLY", private_test="NEVER_SAVE", internal_note="NEVER_SAVE")
        self.posts += [post(37, content="NEVER_SAVE", hidden=True), post(38, content="NEVER_SAVE", deleted_at="x"),
                       post(39, content="NEVER_SAVE", post_type=4), post(40, content="NEVER_SAVE", user_deleted=True)]
        result = self.refresh()
        self.assertNotIn("EARLY_APPLICANT_EVIDENCE", str(result))
        raw = self.store.get_meta(mcp_history.KEY + "101")
        self.assertNotIn("NEVER_SAVE", raw)
        self.assertNotIn("EARLY_APPLICANT_EVIDENCE", self.store.get_meta("mcp_board"))
        old = self.invoke("applicant_updates", topic_id="101")
        self.assertEqual([p["floor"] for p in old["posts"]], [1, 32, 33, 34, 35, 36])
        self.assertEqual(old["omitted_applicant_replies"], 28)
        with patch.object(legacy, "_TOPIC_SNAPSHOT", (None, {})), patch.object(legacy, "_APPLICANT_SNAPSHOT", {}):
            index = self.index()
            self.assertEqual(index["total"], 36)
            self.assertTrue(index["complete"])
            self.assertNotIn("text", index["items"][0])
            self.assertEqual([r["role"] for r in index["items"][:3]], ["applicant", "committee", "community"])
            second = self.index(offset=index["next_offset"], version=index["version"])
            self.assertEqual([r["floor"] for r in second["items"]], list(range(31, 37)))
            self.assertIsNone(second["next_offset"])
            self.assertEqual(self.read(4, version=index["items"][3]["version"])["text"], "EARLY_APPLICANT_EVIDENCE")
            self.assertEqual(self.read(3)["text"], "OTHER_PUBLIC_REPLY")
            self.assertEqual(self.read(3)["link"], "https://talk.nervos.org/t/101/3")
            self.assertFalse(self.read(39)["cached"])

    def test_resume_redacts_before_splitting_and_does_not_change_vote_version(self):
        text = "甲" * 4995 + " key@example.org " + "乙" * 6980 + " api_key=topsecretword123 " + "终" * 15001
        self.posts[0]["cooked"] = text
        self.posts[-1]["cooked"] = "申" * 23996 + " ntn_secretlongvalue " + "补充"
        self.refresh()
        saved = self.store.get_meta(mcp_history.KEY + "101")
        for value in ("key@example.org", "topsecretword123", "secretlongvalue"):
            self.assertNotIn(value, saved)
        project = self.invoke("get_project", topic_id="101")
        self.assertEqual(project["proposal"], mcp_tools.clean(text)[:5000])
        self.assertTrue(project["proposal_info"]["truncated"])
        self.assertEqual(project["proposal_info"]["next_offset"], 5000)
        self.assertEqual(project["latest"]["next_offset"], 24000)
        self.assertNotEqual(project["version"], project["proposal_info"]["version"])
        self.assertNotIn("secretlongvalue", str(project))
        for floor, preview, original in [(1, project["proposal_info"], project["proposal"]),
                                         (36, project["latest"], project["latest"]["text"])]:
            part = preview
            while part["next_offset"] is not None:
                part = self.read(floor, version=preview["version"], offset=part["next_offset"])
                original += part["text"]
            self.assertEqual(original, mcp_tools.clean(self.posts[floor-1]["cooked"]))
            self.assertFalse(part["truncated"])

    def test_edits_reject_stale_versions_including_index_and_same_text_different_floor(self):
        self.posts[0]["cooked"] = self.posts[1]["cooked"] = "x" * 12345
        self.refresh()
        first, index = self.read(), self.index()
        with self.assertRaises(ValueError):
            self.read(2, offset=first["next_offset"], version=first["version"])
        with self.assertRaises(ValueError):
            self.read(offset=1)
        with self.assertRaises(ValueError):
            self.index(offset=index["next_offset"])
        self.posts[0]["cooked"] += "new"
        self.refresh()
        with self.assertRaises(ValueError):
            self.read(offset=first["next_offset"], version=first["version"])
        with self.assertRaises(ValueError):
            self.index(offset=index["next_offset"], version=index["version"])

    def test_partial_refresh_stays_stale_and_cannot_borrow_other_topics(self):
        ok = self.refresh()
        original = self.posts
        for data in [dict(id=101, _fetch_incomplete=True), dict(id=202), dict(id=101)]:
            row = post(1, content="FOREIGN", topic_id=202 if len(data) == 1 else 101)
            self.posts = forum.TopicPosts(dict(data, post_stream=dict(posts=[row])))
            self.assertEqual(self.refresh()["failed_topics"], ["101"])
            item = self.read()
            self.assertTrue(item["stale"])
            self.assertEqual(item["as_of"], ok["updated_at"])
            self.assertNotIn("FOREIGN", str(item))
            self.assertFalse(legacy.topic_snapshot(ok))
        self.posts = original[:4]
        self.refresh()
        self.assertFalse(self.read()["stale"])
        self.assertFalse(self.read(5)["cached"])
        self.assertFalse(self.invoke("list_topic_posts", topic_id="202")["cached"])

    def test_legacy_snapshot_flags_uncertain_end_and_is_preserved_during_upgrade(self):
        old = {"at": "2026-12-21", "posts": {"101": [dict(floor=1, text="首" * 24000, at="then")]}}
        self.store.set_meta("mcp_board", json.dumps(old))
        result = self.read()
        self.assertFalse(result["complete"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["source"], "legacy_preview")
        with self.store.transaction() as conn:
            mcp_tools.save_agenda(conn, {"updated_at": "2026-12-25", "failed_topics": ["101"]}, {})
        last = self.read(offset=result["next_offset"], version=result["version"])
        self.assertTrue(last["stale"] and last["truncated"])
        self.assertIsNone(last["next_offset"])
        self.assertEqual(len(last["text"]), 12000)
        self.assertEqual(last["as_of"], old["at"])

    def test_export_restores_public_history_without_grants_or_duplicate_mcp_bodies(self):
        self.posts[2]["cooked"] = "INSPECT_THIS api_key=PRIVATE_VALUE"
        self.refresh()
        expected = self.read(3)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "snapshot.db"
            data_export._snapshot_database(self.store.path, target)
            restored = Store(target)
            with restored.read_snapshot() as conn:
                conn.execute("PRAGMA query_only=ON")
                self.assertFalse(conn.execute("SELECT 1 FROM ai_grants").fetchall())
                self.assertFalse(conn.execute("SELECT 1 FROM ai_tokens").fetchall())
                values = [r[0] for r in conn.execute("SELECT value FROM meta WHERE key GLOB 'mcp_*'")]
                self.assertEqual(str(values).count("INSPECT_THIS"), 1)
                self.assertNotIn("PRIVATE_VALUE", str(values))
                self.assertEqual(mcp_history.read(conn, "101", 3, 0, ""), expected)

    def test_archived_normalized_cache_exact_topic_only_and_no_hidden_fields(self):
        data = self.board["topic_text_cache"] = {"101": dict(fetched_at=1760000000,
                value=dict(id=202, posts=[dict(post_number=1, text="FOREIGN")]))}
        self.assertFalse(self.read()["cached"])
        data["101"]["value"] = dict(id=101, posts=[
            dict(post_number=1, username="author", text="Body", extra="FORBIDDEN"),
            dict(post_number=23, username="author", text="Historic"),
            dict(post_number=24, username="author", text="FORBIDDEN", hidden=True)])
        old = self.read(23)
        self.assertEqual(old["text"], "Historic")
        self.assertFalse(old["complete"])
        self.assertEqual(old["source"], "topic_text_cache")
        self.assertEqual(old["as_of"], datetime.fromtimestamp(1760000000, timezone.utc).isoformat())
        self.assertNotIn("FORBIDDEN", str(self.index()))
        self.assertFalse(self.read(24)["cached"])
        data["202"] = dict(value=dict(id=202, posts=[dict(post_number=1, text="NEVER")]))
        self.assertFalse(self.invoke("read_topic_post", topic_id="202")["cached"])

    def test_no_access_for_guest_or_revoked_grant_and_no_malformed_cursors(self):
        for bad in ["", "01", "1/2", "101?x=1", "０１", 101]:
            with self.assertRaises(ValueError):
                self.invoke("read_topic_post", topic_id=bad)
        for floor in [0, False, 1.5, "2", -1]:
            with self.assertRaises(ValueError):
                self.read(floor)
        for args in [dict(offset=-1), dict(offset=1), dict(offset=True), dict(version="bad")]:
            with self.assertRaises(ValueError):
                self.index(**args)
        with self.store.read_snapshot() as db:
            for name, args in [("read_topic_post", ["101"]), ("list_topic_posts", ["101"]),
                               ("applicant_updates", ["101"]), ("search_ecosystem", ["x"])]:
                with self.assertRaises(PermissionError):
                    self.f.tools[name](db, {"member": "guest"}, *args)
        self.f.bindings.clear()
        with self.assertRaises(PermissionError):
            self.index()


class Search(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.CommitteeTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.store = f.store
        self.posts = [dict(id=5, title="Spark Program | Fiber Ledger", aliases=["FLedger"], note="NOT_SHARED"),
                      dict(id=6, title="Fiber Ledger Pro", tags=["wallet"], short_name="FLedger"),
                      dict(id=7, title="Another", content="A Fiber Ledger adapter for wallets")]
        legacy.load_cache.return_value = {"classified": {"pending": self.posts}}
        self.catalog = self.enterContext(tempfile.TemporaryDirectory())
        self.file = Path(self.catalog) / "ckb" / "existing-projects.md"
        self.file.parent.mkdir()
        self.file.write_text("""## 开发工具
| 项目 | 用途 |
|------|------|
| CCC（CKBers' Codebase） | JS SDK |
| Fiber Node (FNN) | Network |
| .bit（原 DAS） | 域名 |
| Wallet A / Wallet B | Multi-wallet |
""", encoding="utf-8")
        self.enterContext(patch.object(legacy, "knowledge_root", return_value=Path(self.catalog)))

    def query(self, text, offset=0):
        with self.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            value = self.f.tools["search_ecosystem"](conn, {"member": "hanssen"}, text, offset)
            self.assertTrue(value["references_only"])
            return value

    def test_lexical_rank_exact_then_title_then_body_never_bind_similar_names(self):
        before = self.store.query("SELECT * FROM projects")
        rows = self.query("fiber-ledger")["items"]
        self.assertEqual([r["topic_id"] for r in rows], ["5", "6", "7"])
        self.assertTrue(rows[0]["score"] > rows[1]["score"] > rows[2]["score"])
        self.assertEqual(rows[0]["link"], "https://talk.nervos.org/t/5")
        ties = self.query("FLedger")["items"]
        self.assertEqual({r["topic_id"] for r in ties}, {"5", "6"})
        self.assertEqual(ties[0]["score"], ties[1]["score"])
        self.assertEqual(self.query("#6")["items"][0]["topic_id"], "6")
        self.assertEqual([r["topic_id"] for r in self.query("fiber wallet")["items"]], ["6", "7"])
        self.assertFalse(self.query("not_shared")["items"])
        self.assertEqual(before, self.store.query("SELECT * FROM projects"))
        self.assertNotIn("NOT_SHARED", str(rows))

    def test_project_list_keeps_existing_filters_order_and_no_knowledge_rows(self):
        default = self.f.call("list_projects", bucket="pending")
        self.assertEqual([r["topic_id"] for r in default["items"]], ["5", "6", "7"])
        self.assertNotIn("score", default["items"][0])
        self.assertEqual(self.f.call("list_projects", query="FLEDGER", bucket="pending")["total"], 2)
        self.assertFalse(self.f.call("list_projects", query="FNN")["items"])
        legacy.load_cache.return_value["classified"]["completion"] = [dict(id=8, title="FLedger Archived")]
        self.assertEqual(self.f.call("list_projects", query="FLedger")["total"], 3)
        self.assertEqual({row["topic_id"] for row in self.f.call(
            "list_projects", query="FLedger", agenda_only=True)["items"]}, {"5", "6"})
        with self.assertRaises(ValueError):
            self.f.call("list_projects", query="FNN", bucket="timeline")

    def test_catalog_alias_and_manual_scope_exclusions(self):
        for query, target in [("DAS", ".bit"), ("FNN", "Fiber Node"), ("CKBers' Codebase", "CCC")]:
            row = self.query(query)["items"][0]
            self.assertIn(target, row["title"])
            self.assertIn("别名", row["match"])
            self.assertEqual(row["source"], "ckb/existing-projects.md")
            self.assertFalse(row["topic_id"] or row["link"])
        with patch.object(legacy, "knowledge_scopes", return_value={"ckb/existing-projects.md":"manual"}):
            self.assertFalse(self.query("FNN")["items"])
        self.file.rename(self.file.with_suffix(".private"))
        self.file.symlink_to(self.file.with_suffix(".private"))
        self.assertFalse(self.query("FNN")["items"])

    def test_stable_paging_and_invalid_input(self):
        self.posts.extend(dict(id=i, title="Ledger %d" % i) for i in range(102, 117))
        first = self.query("ledger")
        rest = self.query("ledger", first["next_offset"])
        self.assertEqual(len(first["items"]), 12)
        self.assertEqual(len({r["topic_id"] for r in first["items"] + rest["items"]}), first["total"])
        self.assertIsNone(rest["next_offset"])
        for value in ["", " ", "x" * 121, "!!!"]:
            with self.assertRaises(ValueError):
                self.query(value)
