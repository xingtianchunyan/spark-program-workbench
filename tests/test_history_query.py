"""A proposal link is review evidence, not a project assignment."""
import json
import unittest

import test_history_store as fixtures
from spark_web import history_query as query, history_store, storage
from tools.migrate_history import check_index


class HistoricalIndex(unittest.TestCase):
    def setUp(self):
        self.arc = fixtures.Archive()
        self.addCleanup(self.arc.doCleanups)
        self.arc.setUp()
        self.posts = self.arc.talk()
        for post in self.posts:
            post["thread_complete"] = True
        self.tracking = self.arc.tracking["projects"][0]
        self.tracking["name"] = "Project"
        self.package = self.arc.package
        self.unlinked = next(p for p in self.package["pages"] if p["id"] == "completed_projects")
        self.unlinked["body"]["text"] = "- 项目申请案 / Project Proposal: <br />[Project](https://talk.nervos.org/t/p/900/1?u=private)"

    def read(self, params="", *, unassigned=False):
        with self.arc.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            return query.query(conn, params, unassigned=unassigned)

    def test_proposal_and_reply_counts_keep_contacts_private(self):
        self.posts[0]["contact_body"] += "\nEmail: team@example.invalid\nTG: hidden"
        self.tracking["name"] = "<b>Project</b>"
        info = self.arc.save()
        data = self.read("topic_id=900")
        self.assertEqual(data["revision"], storage.checksum(info))
        row, = data["items"]
        self.assertEqual((row["name"], row["scope"], row["project_pages"], row["child_pages"],
                          row["attachments"]), ("Project", "tracked", 1, 1, 1))
        self.assertEqual(row["contact"], dict(state="unverified", hint_count=3, source_floors=[1, 3],
                                               posts_checked=2, complete=True))
        self.assertEqual(self.read("topic_id=901")["items"], [])
        for word in ("hidden", "team@", "applicant", "username", "Author", "contact_body", "<b>"):
            self.assertNotIn(word, json.dumps(data))

    def test_no_verified_directory_is_inferred_from_missing_or_truncated_contacts(self):
        self.posts[0]["contact_body"] = "No statement"
        self.posts[1].update(complete=False, truncated=True)
        self.arc.save()
        item, = self.read()["items"]
        self.assertEqual(item["contact"], dict(state="unknown", hint_count=0, source_floors=[],
                                               posts_checked=2, complete=False))

    def test_complete_posts_do_not_prove_complete_thread(self):
        del self.posts[0]["thread_complete"]
        self.arc.save()
        item, = self.read()["items"]
        self.assertFalse(item["contact"]["complete"])
        self.assertEqual(item["contact"]["hint_count"], 2)

    def test_non_forum_directory_no_public_contact_claims_or_proposals(self):
        self.package.update(directory=dict(state="verified", count=1, source="fixture"),
                            contacts=[dict(id="secret", topic_id="900", body=dict(source="directory",
                                                                                value="private"))])
        self.arc.save()
        item, = self.read()["items"]
        self.assertIsNone(item["contact"]["hint_count"])
        self.assertIsNone(item["contact"]["posts_checked"])
        self.assertIsNone(item["proposal_url"])
        self.assertIsNone(self.read(unassigned=True)["items"][0]["candidate"])

    def test_structured_legacy_text_never_becomes_a_private_title_or_link(self):
        self.tracking["name"] = {"personal": "hidden"}
        self.unlinked["body"]["text"] = [{"text": "Project Proposal: https://talk.nervos.org/t/900"}]
        for row in self.package["rows"]:
            if row["kind"] == "completed_projects":
                row["fields"]["title"] = ["private"]
        self.arc.save()
        self.assertIsNone(self.read()["items"][0]["name"])
        page, = self.read(unassigned=True)["items"]
        self.assertIsNone(page["name"])
        self.assertIsNone(page["candidate"])

    def test_offline_acceptance_cross_checks_inputs_after_restore(self):
        info = self.arc.save()
        with self.arc.store.read_snapshot() as conn:
            args = (conn, self.arc.tracking, self.package["directory"], info)
            self.assertEqual(check_index(*args), dict(topics=1, unassigned=1, with_candidate=1))
            self.posts.pop()
            with self.assertRaises(ValueError):
                check_index(*args)

    def test_distinct_board_scope_stable_numbers_and_strict_paging(self):
        self.posts.append(dict(self.posts[0], topic_id="11", url="https://talk.nervos.org/t/11/1"))
        self.package["directory"].update(board_only={"11":"author"}, post_count=3)
        self.arc.save()
        p = self.read("limit=1")
        self.assertEqual(p["counts"], dict(tracked=1, board_only=1, with_hints=2, incomplete=0))
        self.assertEqual(p["items"][0]["topic_id"], "11")
        self.assertEqual(p["items"], self.read("scope=board_only")["items"])
        self.assertEqual(self.read("topic_id=11&scope=tracked")["items"], [])
        second = self.read("limit=1&offset=1&revision=" + p["revision"])
        self.assertIsNone(second["next_offset"])
        self.assertEqual(second["items"], self.read("scope=tracked")["items"])
        self.assertEqual(p["counts"], second["counts"])
        self.assertEqual(p["items"] + second["items"], self.read()["items"])
        for raw in ("scope=ready", "scope=all&scope=tracked", "limit=010", "limit=101", "limit=%FF",
                    "limit=1&&offset=0", "offset=1", "topic_id=" + "9"*19, "x"*513, "topic_id=900.0"):
            with self.subTest(raw=raw), self.assertRaises(query.Invalid):
                self.read(raw)
        with self.assertRaises(query.Invalid):
            self.read("scope=tracked", unassigned=True)
        with self.assertRaises(query.Conflict):
            self.read("revision="+"0"*64)

    def test_missing_topic_includes_warning_about_already_linked_page(self):
        self.arc.save()
        data = self.read(unassigned=True)
        row, = data["items"]
        self.assertEqual(data["counts"], dict(with_candidate=1, without_candidate=0))
        self.assertEqual(row["reason"], "missing_topic")
        self.assertEqual(row["candidate"], dict(topic_id="900", proposal_url="https://talk.nervos.org/t/900/1",
                                                assigned_pages=1, other_candidates=0))
        self.assertTrue(all(s not in json.dumps(row) for s in ("private", "completed_projects", "wallet")))
        self.assertEqual(self.read()["items"][0]["project_pages"], 1)
        self.assertEqual(self.read(unassigned=True), data)

    def test_children_and_attachments_do_not_inflate_unassigned_or_link_a_second_page(self):
        page = next(r for r in self.package["rows"] if r["row_id"] == "ongoing_projects")
        page["fields"]["topic_id"] = ""
        self.package["pages"][0]["body"]["text"] = self.unlinked["body"]["text"]
        self.arc.save()
        data = self.read(unassigned=True)
        self.assertEqual(data["total"], 2)
        self.assertEqual(len({i["page_id"] for i in data["items"]}), 2)
        self.assertEqual([i["candidate"]["other_candidates"] for i in data["items"]], [1, 1])
        self.assertEqual(self.read()["items"][0]["attachments"], 0)

    def test_conflicting_or_unknown_structured_topic_is_never_overridden_by_text(self):
        for row in self.package["rows"]:
            if row["kind"] == "ongoing_projects":
                row["fields"]["proposal_url"] = "https://talk.nervos.org/t/901"
            if row["kind"] == "completed_projects":
                row["fields"]["topic_id"] = "901"
        self.arc.save()
        rows = self.read(unassigned=True)["items"]
        self.assertCountEqual([r["reason"] for r in rows], ["unknown_topic", "topic_conflict"])
        self.assertTrue(all(r["candidate"] is None for r in rows))

    def test_metadata_and_payload_must_agree_in_the_same_snapshot(self):
        self.arc.save()
        with self.arc.store.transaction() as db:
            db.execute("UPDATE history_sources_v1 SET topic='901' WHERE kind='talk_hint'")
        with self.arc.store.read_snapshot() as db, self.assertRaises(ValueError):
            list(history_store.lookup(db, "901", "talk_hint"))
        with self.assertRaises(ValueError):
            self.read("topic_id=900")

    def test_mutation_in_attachment_or_paired_ledger_fails_both_queries(self):
        self.arc.save()
        for sql in ("UPDATE history_sources_v1 SET payload='{}' WHERE kind='media'",
                    "UPDATE fund_sources_v1 SET body='{}' WHERE kind='project_page'"):
            with self.arc.store.transaction() as db:
                db.execute(sql)
                for route in (True, False):
                    with self.assertRaises(ValueError):
                        query.query(db, "", unassigned=route)
                db.rollback()

    def test_proposal_field_keeps_only_explicit_main_posts(self):
        prefix = "项目申请案："
        url = "https://talk.nervos.org/t/900"
        self.assertEqual(query._proposal(prefix + url), "900")
        self.assertEqual(query._proposal("Project Proposal: " + url + "/1#p-123"), "900")
        for value in ("see " + url, "结项报告：" + url, prefix+url+"/9", prefix+url+"?a=1 "+url,
                      "~~~md\n"+prefix+url+"\n~~~", "    "+prefix+url,
                      prefix+f"[talk.nervos.org/t/901]({url})", prefix+f"[/t/901]({url})",
                      prefix+"https://talk.nervos.org.bad/t/900", prefix+"https://talk.nervos.org@evil/t/900",
                      prefix+"https://other.example/t/900", prefix+url+"\n"+prefix+url,
                      prefix+f"[{url}1]({url})", prefix+f"[wrong](https://evil.test/?q={url})",
                      prefix+url+"/10/1", prefix+url+"/001", prefix+"https://talk.nervos.org/t/001"):
            with self.subTest(value=value):
                self.assertIsNone(query._proposal(value))
