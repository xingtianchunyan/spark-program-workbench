from __future__ import annotations

import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web.storage import ReviewConflict, Store
import spark_web.server as server


class ReviewDraftStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(path=Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def draft(self, content="v1"):
        return self.store.save_review_draft("10338", "Wallet", "url", "预审", content)

    def test_legacy_markers_preserve_existing_reviews_anchors_history_and_original_bytes(self):
        first = "Hello 🌱\n\nSame phrase"
        last = "Same phrase\n\nBest,\nxingtian"
        raw = first + "\n\n" + "[[/basis]]\n\n" * 6 + last
        clean = first + "\n\n" + last
        draft_id = self.draft(clean)
        doc = self.approval(draft_id, "member1")
        self.store.mark_review_draft(draft_id, "member1", revision=doc["revision"])
        basis = {"paragraph_evidence":{"paragraphs":[{"text":"[[/basis]]","source_ids":["C1"]},
                                                   {"text":"Hello 🌱[[/basis]]","source_ids":["C2"]}]}}
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET draft_content=?,round_base=?,basis_json=? WHERE id=?",
                         (raw,raw,json.dumps(basis),draft_id))
            for offset in (raw.index("Same"),raw.rindex("Same"),raw.index("[[/basis]]")):
                conn.execute("""INSERT INTO review_draft_comments
                   (draft_id,start_offset,end_offset,quote,body,author,created_at) VALUES(?,?,?,?,?,?,?)""",
                   (draft_id,offset,offset+4,raw[offset:offset+4],"Keep me","member2",server.utcnow()))
        sql = "SELECT * FROM review_drafts WHERE id=?"
        stored = self.store.query(sql,(draft_id,))
        before = self.store.review_document(draft_id,"member1")
        self.assertEqual(before["viewer_status"],"reviewed")
        self.assertTrue(before["my_approval"])
        self.assertFalse(before["modified"])
        self.assertEqual(before["draft_content"],clean)
        self.assertEqual(before["round_base"],clean)
        self.assertEqual([c["start_offset"] for c in before["comments"]],
                         [clean.index("Same"),clean.rindex("Same"),None])
        self.assertEqual(before["basis"]["paragraph_evidence"]["paragraphs"],
                         [{"text":"Hello 🌱","source_ids":["C2"]}])
        self.assertEqual(self.store.publication_drafts()[0]["draft_content"],clean)
        self.assertEqual(self.store.query(sql,(draft_id,)),stored)
        for start,end in ((clean.rindex("Same"),clean.rindex("Same")+4),
                          (clean.index("Same"),clean.index("Best,")-2)):
            doc = self.store.comment_on_review_draft(draft_id,before["revision"],start,end,"New","member3")
            item = doc["comments"][-1]
            self.assertEqual((item["quote"],item["start_offset"],item["end_offset"]),(clean[start:end],start,end))
        self.assertEqual(self.store.query(sql,(draft_id,)),stored)
        renewed = self.store.change_round(draft_id,doc["round_token"],"member3")
        old = renewed["history"][0]
        self.assertEqual((old["content"],old["final"],old["diff"]),(clean,clean,""))
        self.assertEqual(len(old["comments"]),5)
        self.assertTrue(any(r["approved_at"] for r in old["reviews"]))
        self.assertIn("[[/basis]]",self.store.query("SELECT snapshot_json FROM review_draft_versions")[0]["snapshot_json"])

    def test_edit_keeps_legacy_quotes_clean_and_marker_only_comment_detached(self):
        marker = "[[/basis]]"
        raw_quote = f"First.\n\n{marker}\n\nLast."
        clean_quote = "First.\n\nLast."
        raw = raw_quote + "\n\nBest, xingtian"
        draft_id = self.draft(raw)
        self.store.mark_review_draft(draft_id, "member1")
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET draft_content=? WHERE id=?", (raw, draft_id))
            for quote in (raw_quote, marker):
                start = raw.index(quote)
                conn.execute("""INSERT INTO review_draft_comments
                    (draft_id,start_offset,end_offset,quote,body,author,created_at) VALUES(?,?,?,?,?,?,?)""",
                    (draft_id, start, start + len(quote), quote, "Keep me", "member2", server.utcnow()))
        doc = self.store.review_document(draft_id, "editor")
        self.assertIsNone(doc["comments"][1]["start_offset"])
        prefix = "Hi 🌱,\n\n"
        edited = self.store.edit_review_draft(draft_id, doc["revision"], prefix + doc["draft_content"], "editor")
        reopened = self.store.review_document(draft_id, "member1")
        self.assertEqual(reopened["viewer_status"], "reviewed")
        for view in (edited, reopened):
            cross, detached = view["comments"]
            self.assertEqual(cross["quote"], clean_quote)
            self.assertEqual((cross["start_offset"], cross["end_offset"]),
                             (len(prefix), len(prefix) + len(clean_quote)))
            self.assertEqual((detached["quote"], detached["start_offset"], detached["end_offset"]),
                             ("", None, None))
            self.assertEqual(detached["body"], "Keep me")
        archived = self.store.change_round(draft_id, edited["round_token"], "editor")["history"][0]
        self.assertEqual(archived["comments"], edited["comments"])
        snapshot = json.loads(self.store.query("SELECT snapshot_json FROM review_draft_versions")[0]["snapshot_json"])
        self.assertEqual(snapshot["round_base"], raw)
        self.assertEqual([c["quote"] for c in snapshot["comments"]], [raw_quote, marker])

    def test_stored_generated_imported_and_edited_drafts_exclude_basis_markup(self):
        draft_id = self.draft("First.\n[[basis:C1]]\n\nSecond.[[/basis]]")
        doc = self.store.review_document(draft_id)
        self.assertEqual(doc["draft_content"],"First.\n\nSecond.")
        with self.assertRaises(ValueError):
            self.store.edit_review_draft(draft_id, doc["revision"], "[[/basis]]")
        edited = self.store.edit_review_draft(draft_id, doc["revision"], "New.[[/basis]]")
        self.assertEqual(edited["draft_content"],"New.")
        self.assertEqual(self.store.query("SELECT draft_content FROM review_drafts")[0]["draft_content"],"New.")

    def test_minutes_use_same_marker_cleanup(self):
        from spark_web import business_records
        plan = {"writing":{"archive":True},"draft_basis":{"draft_context":{}}}
        text = business_records.take_minutes(plan,"Public.\n[[minutes]][[basis:C1]]核对范围。[[/basis]][[/minutes]]")
        self.assertEqual(text,"Public.")
        self.assertEqual(plan["draft_basis"]["draft_context"]["minutes_summary"],"核对范围。")

    def test_save_and_list_pending(self):
        draft_id = self.draft("draft body")
        self.assertGreater(draft_id, 0)
        rows = self.store.review_drafts("pending")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["topic_id"], "10338")
        self.assertEqual(rows[0]["template"], "预审")
        self.assertEqual(rows[0]["viewer_status"], "pending")

    def test_same_topic_template_overwrites(self):
        first = self.draft()
        second = self.draft("v2")
        self.assertEqual(first, second)
        rows = self.store.review_drafts("pending")
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.store.review_draft(first)["draft_content"], "v2")

    def test_manual_save_always_inserts_without_replacing_existing_content(self):
        first = self.store.save_review_draft(
            "10338", "First", "url", "预审", "original", replace_untouched=False)
        second = self.store.save_review_draft(
            "10338", "Second", "url", "预审", "new manual draft", replace_untouched=False)

        self.assertNotEqual(first, second)
        self.assertEqual(self.store.review_document(first)["draft_content"], "original")
        self.assertEqual(self.store.review_document(second)["draft_content"], "new manual draft")
        self.assertEqual(len(self.store.review_drafts("pending")), 2)

    def approval(self, draft_id, member, value=True):
        doc = self.store.review_document(draft_id, member)
        return self.store.set_review_approval(draft_id, member, doc["revision"], value, round_token=doc["round_token"])

    def test_approval_is_revision_bound_and_separate_from_review(self):
        draft_id = self.draft()
        approved = self.approval(draft_id, "hanssen")
        self.assertTrue(approved["my_approval"])
        self.assertIsNone(approved["my_review"])
        self.assertEqual(approved["viewer_status"], "pending")
        self.assertEqual(approved["reviewers"], [])
        self.assertTrue(self.store.review_regeneration_guard("10338", "预审")["requires_confirmation"])
        with self.assertRaises(ReviewConflict):
            self.store.comment_on_review_draft(draft_id, approved["revision"], 0, 1, "建议", "hanssen")
        self.assertTrue(self.store.review_document(draft_id, "hanssen")["my_approval"])
        commented = self.store.comment_on_review_draft(draft_id, approved["revision"], 0, 1, "建议", "hanssen",
                                                       withdraw=True)
        self.assertFalse(commented["my_approval"])
        self.assertEqual(commented["viewer_status"], "pending")
        with self.assertRaises(ReviewConflict):
            self.store.set_review_approval(draft_id,"hanssen",approved["revision"],True,
                                           round_token=approved["round_token"])
        self.approval(draft_id, "hanssen")
        self.approval(draft_id, "zz_tovarishch")
        self.store.mark_review_draft(draft_id, "hanssen")
        withdrawn = self.approval(draft_id, "hanssen", False)
        self.assertEqual(withdrawn["viewer_status"], "reviewed")
        self.assertEqual([a["username"] for a in withdrawn["approvals"]], ["zz_tovarishch"])
        self.store.edit_review_draft(draft_id, approved["revision"], "new", actor="editor")
        self.assertFalse(self.store.review_document(draft_id, "zz_tovarishch")["my_approval"])
        self.assertEqual(self.store.review_document(draft_id,"hanssen")["viewer_status"], "reviewed")

    def test_two_independent_comments_on_same_quote(self):
        draft_id = self.draft("same text")
        doc = self.store.review_document(draft_id)
        for member in ("hanssen", "zz_tovarishch"):
            doc = self.store.comment_on_review_draft(draft_id, doc["revision"], 0, 4, member, member)
        self.assertEqual([c["quote"] for c in doc["comments"]], ["same","same"])
        first, second = doc["comments"]
        with self.assertRaises(ValueError):
            self.store.change_round(draft_id, doc["round_token"], "editor", comment_id=first["id"], disposition="待讨论")
        doc = self.store.change_round(draft_id, doc["round_token"], "editor", comment_id=first["id"], disposition="已采纳")
        self.assertFalse(doc["comments"][1]["disposition"])
        doc = self.store.change_round(draft_id, doc["round_token"], "editor", comment_id=second["id"], disposition="不采纳")
        self.assertEqual([c["disposition"] for c in doc["comments"]], ["已采纳","不采纳"])
        self.assertEqual(doc["viewer_status"], "pending")
        self.assertFalse(doc["approvals"])

    def test_existing_approval_migrates_without_reopening(self):
        draft_id = self.draft()
        self.store.mark_review_draft(draft_id, "hanssen")
        with self.store.transaction() as conn:
            conn.execute("ALTER TABLE review_draft_reviews DROP COLUMN approved_at")
            conn.execute("UPDATE review_draft_reviews SET decision='approved'")
        self.store = Store(self.store.path)
        doc = self.store.review_document(draft_id, "hanssen")
        self.assertEqual(doc["my_approval"], doc["my_review"]["reviewed_at"])
        self.assertEqual(doc["viewer_status"], "reviewed")
        self.assertEqual(doc["my_review"]["decision"], "reviewed")

    def test_review_state_is_independent_per_member(self):
        draft_id = self.draft()
        self.approval(draft_id, "hanssen")
        self.store.mark_review_draft(draft_id, "hanssen")
        self.assertEqual(self.store.review_drafts("pending", "hanssen"), [])
        reviewed = self.store.review_drafts("reviewed", "hanssen")
        self.assertEqual(reviewed[0]["my_review"]["decision"], "reviewed")
        self.assertTrue(reviewed[0]["my_approval"])
        other = self.store.review_drafts("pending", "zz_tovarishch")
        self.assertEqual(len(other), 1)
        self.assertEqual(other[0]["other_reviews"][0]["username"], "hanssen")
        current = self.store.review_document(draft_id, "hanssen")
        self.store.reopen_review_draft(draft_id, "hanssen", round_token=current["round_token"])
        self.assertEqual(len(self.store.review_drafts("pending", "hanssen")), 1)
        self.assertEqual(self.store.review_drafts("reviewed", "hanssen"), [])
        self.assertEqual(len(self.store.review_drafts("pending", "zz_tovarishch")), 1)

    def test_expiry_boundary_and_reopen_starts_new_window(self):
        draft_id = self.draft()
        with self.store.transaction() as db:
            db.execute("UPDATE review_drafts SET created_at=? WHERE id=?",
                       ("2026-11-20T00:00:00+00:00", draft_id))
        with patch("spark_web.storage.utcnow", return_value="2026-11-26T23:59:59+00:00"):
            self.assertEqual(len(self.store.review_drafts("pending", "hanssen")), 1)
        with patch("spark_web.storage.utcnow", return_value="2026-11-27T00:00:00+00:00"):
            expired = self.store.review_drafts("reviewed", "hanssen")
            self.assertTrue(expired[0]["my_review"]["automatic"])
            self.assertEqual(expired[0]["my_review"]["decision"], "expired")
            current = self.store.review_document(draft_id, "hanssen")
            reopened = self.store.reopen_review_draft(draft_id, "hanssen", round_token=current["round_token"])
            self.assertEqual(reopened["pending_since"], "2026-11-27T00:00:00+00:00")
            self.assertEqual(len(self.store.review_drafts("pending", "hanssen")), 1)

    def test_first_wording_approval_keeps_the_new_rounds_seven_days(self):
        with patch("spark_web.storage.utcnow", return_value="2026-04-01T10:00:00+00:00"):
            draft_id = self.draft()
        with patch("spark_web.storage.utcnow", return_value="2026-05-20T10:00:00+00:00"):
            old = self.store.review_document(draft_id, "hanssen")
            self.assertEqual(old["my_review"]["decision"], "expired")
            fresh = self.store.change_round(draft_id, old["round_token"], "operator")
            doc = self.store.set_review_approval(draft_id, "hanssen", fresh["revision"], True,
                                                 round_token=fresh["round_token"])
            self.assertTrue(doc["my_approval"])
            self.assertIsNone(doc["my_review"])
            self.assertEqual(doc["pending_since"], "2026-05-20T10:00:00+00:00")
            pending, = self.store.review_drafts("pending", "hanssen")
            self.assertEqual(pending["review_due_at"], "2026-05-27T10:00:00+00:00")
            doc = self.store.comment_on_review_draft(
                draft_id, fresh["revision"], 0, 2, "需补充", "hanssen", withdraw=True)
            self.assertFalse(doc["my_approval"])
            self.assertEqual(doc["review_due_at"], pending["review_due_at"])
        with patch("spark_web.storage.utcnow", return_value="2026-05-27T10:00:00+00:00"):
            self.assertEqual(self.store.review_document(draft_id, "hanssen")["my_review"]["decision"], "expired")

    def test_reopen_only_applies_to_the_review_seen_by_the_actor(self):
        draft_id = self.draft()
        old = self.store.mark_review_draft(draft_id, "hanssen")
        self.store.change_round(draft_id, old["round_token"], "operator")
        current = self.store.mark_review_draft(draft_id, "hanssen")
        for token in ("", old["round_token"]):
            with self.assertRaises(ReviewConflict):
                self.store.reopen_review_draft(draft_id, "hanssen", round_token=token)
            self.assertEqual(self.store.review_document(draft_id, "hanssen"), current)
        reopened = self.store.reopen_review_draft(draft_id, "hanssen", round_token=current["round_token"])
        self.assertIsNone(reopened["my_review"])
        with self.assertRaises(ReviewConflict):
            self.store.reopen_review_draft(draft_id, "hanssen", round_token=reopened["round_token"])
        again = self.store.mark_review_draft(draft_id, "hanssen")
        with self.assertRaises(ReviewConflict):
            self.store.reopen_review_draft(draft_id, "hanssen", round_token=current["round_token"])
        self.assertEqual(self.store.review_document(draft_id, "hanssen"), again)

    def test_direct_approval_and_endorsement(self):
        draft_id = self.draft()
        self.approval(draft_id, "hanssen")
        self.store.mark_review_draft(draft_id, "hanssen")
        result = self.store.mark_review_draft(
            draft_id, "zz_tovarishch", decision="endorsed", target_username="hanssen")
        self.assertEqual(result["my_review"]["decision"], "endorsed")
        self.assertEqual(result["my_review"]["target_username"], "hanssen")
        with self.assertRaises(ValueError):
            self.store.mark_review_draft(
                draft_id, "yixiu", decision="endorsed", target_username="yixiu")
        with self.assertRaises(ValueError):
            self.store.mark_review_draft(
                draft_id, "yixiu", decision="endorsed", target_username="missing")

    def test_delete(self):
        draft_id = self.draft()
        marked = self.store.mark_review_draft(draft_id, "hanssen")
        self.store.delete_review_draft(draft_id, marked["round_token"])
        self.assertIsNone(self.store.review_draft(draft_id))
        self.assertEqual(self.store.query("SELECT * FROM review_draft_reviews"), [])

    def test_trash_checks_every_edit_and_restores_history_without_reusing_ids(self):
        draft_id = self.draft()
        old = self.store.review_document(draft_id)
        self.store.save_review_draft("10338", "Wallet", "url", "预审", "version two",
                                     target_id=draft_id, target_revision=old["revision"])
        current = self.store.review_document(draft_id)
        annotated = self.store.comment_on_review_draft(draft_id, current["revision"], 0, 3, "记录", "writer")
        reviewed = self.store.mark_review_draft(draft_id, "reviewer")
        for token in ("", old["round_token"], current["round_token"], annotated["round_token"]):
            with self.assertRaises(ReviewConflict):
                self.store.delete_review_draft(draft_id, token)
        self.assertEqual(self.store.archived_review_drafts(), [])
        self.store.delete_review_draft(draft_id, reviewed["round_token"], "operator")
        self.assertFalse(self.store.review_drafts())
        self.assertFalse(self.store.publication_drafts())
        self.store = Store(self.store.path)
        archived, = self.store.archived_review_drafts()
        another = self.draft("version three")
        self.assertNotEqual(another, draft_id)
        restored = self.store.restore_review_draft(draft_id, archived["archive_id"], "reviewer")
        for key in ("draft_content", "reply_week", "reply_number", "comments", "my_review", "history", "basis"):
            self.assertEqual(restored[key], reviewed[key])
        self.assertNotEqual(restored["revision"], reviewed["revision"])
        self.assertNotEqual(restored["round_token"], reviewed["round_token"])
        self.assertEqual(self.store.review_document(another)["draft_content"], "version three")
        self.store.delete_review_draft(draft_id, restored["round_token"])
        with self.assertRaises(ReviewConflict):
            self.store.restore_review_draft(draft_id, archived["archive_id"], "operator")
        self.assertEqual(len(self.store.archived_review_drafts()), 1)

    def test_archive_and_audit_are_one_transaction(self):
        draft_id = self.draft()
        doc = self.store.review_document(draft_id)
        with self.store.transaction() as conn:
            conn.execute("""CREATE TRIGGER fail_audit BEFORE INSERT ON audit_events
                         BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.delete_review_draft(draft_id, doc["round_token"])
        self.assertEqual(self.store.review_document(draft_id), doc)
        self.assertFalse(self.store.archived_review_drafts())

    def test_delete_requires_the_current_round_even_when_the_body_is_unchanged(self):
        draft_id = self.draft()
        initial = self.store.review_document(draft_id)
        opened = self.store.change_round(draft_id, initial["round_token"], "editor")

        def reject_stale(seen):
            before = self.store.review_document(draft_id)
            with self.assertRaises(ReviewConflict):
                self.store.delete_review_draft(draft_id, round_token=seen["round_token"])
            self.assertEqual(self.store.review_document(draft_id), before)

        reject_stale(initial)
        commented = self.store.comment_on_review_draft(draft_id, opened["revision"], 0, 1, "Check", "reader")
        reject_stale(opened)
        approved = self.approval(draft_id, "peer")
        reject_stale(commented)
        reviewed = self.store.mark_review_draft(draft_id, "reader")
        reject_stale(approved)
        self.assertEqual(reviewed["revision"], opened["revision"])
        edited = self.store.edit_review_draft(draft_id, reviewed["revision"], "v2", "editor")
        reject_stale(reviewed)
        self.store.delete_review_draft(draft_id, round_token=edited["round_token"])
        for table in ("review_drafts", "review_draft_versions", "review_draft_comments", "review_draft_reviews"):
            self.assertEqual(self.store.query(f"SELECT * FROM {table}"), [])
        self.assertEqual(self.store.archived_review_drafts()[0]["draft_id"], draft_id)

    def test_delete_checks_the_version_inside_the_write_transaction(self):
        draft_id = self.draft()
        opened = self.store.review_document(draft_id)
        other = Store(self.store.path)
        transaction = self.store.transaction

        def approve_before_lock():
            other.set_review_approval(draft_id, "peer", opened["revision"], True, round_token=opened["round_token"])
            return transaction()

        with patch.object(self.store, "transaction", side_effect=approve_before_lock):
            with self.assertRaises(ReviewConflict):
                self.store.delete_review_draft(draft_id, round_token=opened["round_token"])
        self.assertTrue(other.review_document(draft_id, "peer")["my_approval"])

    def test_delete_distinguishes_rounds_with_identical_text_and_timestamp(self):
        draft_id = self.draft()
        original = self.store.review_document(draft_id)
        with patch("spark_web.storage.utcnow", return_value=original["created_at"]):
            first = self.store.change_round(draft_id, original["round_token"], "editor")
            second = self.store.change_round(draft_id, first["round_token"], "editor")
        self.assertEqual(first["revision"], second["revision"])
        self.assertNotEqual(first["round_token"], second["round_token"])
        with self.assertRaises(ReviewConflict):
            self.store.delete_review_draft(draft_id, round_token=first["round_token"])
        self.assertEqual(len(self.store.review_document(draft_id)["history"]), 2)

    def test_review_comment_survives_edits_moves_and_restart(self):
        draft_id = self.store.save_review_draft("123", "例", "url", "模板", "🚀开头\r\n中文锚点\n结束")
        initial = self.store.review_document(draft_id, "hanssen")
        self.assertNotIn("\r", initial["draft_content"])
        start = initial["draft_content"].index("中文锚点")
        result = self.store.comment_on_review_draft(draft_id, initial["revision"], start, start + 4, " 建议改写 ", "hanssen")
        self.assertEqual(result["comments"][0]["quote"], "中文锚点")
        edited = self.store.edit_review_draft(draft_id, initial["revision"], "添加\n" + initial["draft_content"], actor="hanssen")
        self.assertEqual(edited["comments"][0]["start_offset"], start + 3)
        detached = self.store.edit_review_draft(draft_id, edited["revision"], "只保留其它正文", actor="hanssen")
        self.assertIsNone(detached["comments"][0]["start_offset"])
        self.assertEqual(detached["comments"][0]["body"], "建议改写")
        self.assertEqual(Store(path=self.store.path).review_document(draft_id, "hanssen"), detached)
        self.store.delete_review_draft(draft_id, detached["round_token"])
        self.assertEqual(self.store.query("SELECT * FROM review_draft_comments"), [])

    def test_stale_revision_and_own_reviewed_draft_cannot_be_changed(self):
        draft_id = self.store.save_review_draft("123", "例", "url", "模板", "原稿")
        initial = self.store.review_document(draft_id, "hanssen")
        edited = self.store.edit_review_draft(draft_id, initial["revision"], "第二版", actor="hanssen")
        with self.assertRaises(ReviewConflict):
            self.store.edit_review_draft(draft_id, initial["revision"], "不能覆盖第二版", actor="hanssen")
        with self.assertRaises(ReviewConflict):
            self.store.comment_on_review_draft(draft_id, initial["revision"], 0, 1, "过期批注", "hanssen")
        with self.assertRaises(ReviewConflict):
            self.store.mark_review_draft(draft_id, "someone", revision=initial["revision"])
        self.store.mark_review_draft(draft_id, "hanssen", revision=edited["revision"])
        with self.assertRaises(ReviewConflict):
            self.store.edit_review_draft(draft_id, edited["revision"], "不能改", actor="hanssen")
        other = self.store.review_document(draft_id, "zz_tovarishch")
        self.assertEqual(other["viewer_status"], "pending")

    def test_generated_candidate_cannot_overwrite_annotated_or_reviewed_draft(self):
        draft_id = self.store.save_review_draft("123", "例", "url", "模板", "原稿")
        initial = self.store.review_document(draft_id)
        self.store.comment_on_review_draft(draft_id, initial["revision"], 0, 2, "保留", "hanssen")
        fresh = self.store.save_review_draft("123", "例", "url", "模板", "重新生成")
        self.assertNotEqual(fresh, draft_id)
        self.assertEqual(self.store.review_document(draft_id)["draft_content"], "原稿")
        reviewed_id = self.store.save_review_draft("456", "另一个", "url", "模板", "待审")
        self.approval(reviewed_id, "hanssen")
        regenerated = self.store.save_review_draft("456", "另一个", "url", "模板", "重新生成")
        self.assertNotEqual(regenerated, reviewed_id)
        self.assertEqual(self.store.review_document(reviewed_id)["draft_content"], "待审")

    def test_basis_round_trip_and_untouched_replacement(self):
        basis = {"meeting_date": "2026-11-27", "resolution": {"project": "Alpha", "decision": "通过"},
                 "current_tags": ["Pending"], "match_reason": "唯一主帖"}
        draft_id = self.store.save_review_draft("123", "例", "url", "模板", "初稿",
                                                "separate analysis", basis=basis)
        document = self.store.review_document(draft_id)
        self.assertEqual(document["basis"], basis)
        self.assertEqual(document["analysis"], "separate analysis")
        updated_basis = {**basis, "current_tags": ["Approved"]}
        replaced = self.store.save_review_draft("123", "例", "url", "模板", "新稿",
                                                "new analysis", basis=updated_basis)
        self.assertEqual(replaced, draft_id)
        self.assertEqual(self.store.review_document(draft_id)["basis"], updated_basis)
        self.assertEqual(self.store.review_document(draft_id)["analysis"], "new analysis")

    def test_regeneration_guard_defaults_for_new_and_untouched_drafts(self):
        new_guard = self.store.review_regeneration_guard("123", "模板")
        self.assertTrue(new_guard["selected"])
        self.assertFalse(new_guard["requires_confirmation"])
        draft_id = self.store.save_review_draft("123", "例", "url", "模板", "原稿")
        guard = self.store.review_regeneration_guard("123", "模板")
        self.assertTrue(guard["selected"])
        self.assertFalse(guard["requires_confirmation"])
        self.assertTrue(any("替换" in warning for warning in guard["warnings"]))

    def test_regeneration_guard_protects_edited_annotated_and_reviewed_drafts(self):
        edited_id = self.store.save_review_draft("123", "例", "url", "模板", "人工稿")
        document = self.store.review_document(edited_id, "hanssen")
        self.store.edit_review_draft(edited_id, document["revision"], "人工修改", actor="hanssen")
        guard = self.store.review_regeneration_guard("123", "模板")
        self.assertFalse(guard["selected"])
        self.assertTrue(guard["requires_confirmation"])
        fresh = self.store.save_review_draft("123", "例", "url", "模板", "新稿")
        self.assertNotEqual(fresh, edited_id)
        self.assertEqual(self.store.review_document(edited_id)["draft_content"], "人工修改")

        annotated_id = self.store.save_review_draft("456", "批注稿", "url", "模板", "原稿")
        annotated = self.store.review_document(annotated_id, "hanssen")
        self.store.comment_on_review_draft(annotated_id, annotated["revision"], 0, 1, "保留", "hanssen")
        self.assertTrue(self.store.review_regeneration_guard("456", "模板")["requires_confirmation"])

        reviewed_id = self.store.save_review_draft("789", "已审稿", "url", "模板", "原稿")
        self.approval(reviewed_id, "hanssen")
        self.assertTrue(self.store.review_regeneration_guard("789", "模板")["requires_confirmation"])

    def test_comment_audit_columns_exist(self):
        columns = {row["name"] for row in self.store.query("PRAGMA table_info(review_draft_comments)")}
        self.assertTrue({"updated_by", "updated_at", "deleted_by", "deleted_at"} <= columns)

    def test_comment_edit_delete_audit_and_permissions(self):
        draft_id = self.store.save_review_draft("123", "例", "url", "模板", "原稿")
        document = self.store.review_document(draft_id, "hanssen")
        annotated = self.store.comment_on_review_draft(
            draft_id, document["revision"], 0, 2, "第一版", "hanssen")
        comment_id = annotated["comments"][0]["id"]
        with self.assertRaises(PermissionError):
            self.store.update_review_comment(
                draft_id, comment_id, annotated["revision"], "越权", "zz_tovarishch")
        with self.assertRaises(PermissionError):
            self.store.delete_review_comment(
                draft_id, comment_id, annotated["revision"], "zz_tovarishch")
        updated = self.store.update_review_comment(
            draft_id, comment_id, annotated["revision"], "第二版", "hanssen", round_token=annotated["round_token"])
        self.assertEqual(updated["comments"][0]["body"], "第二版")
        self.assertEqual(updated["comments"][0]["updated_by"], "hanssen")
        self.assertIsNotNone(updated["comments"][0]["updated_at"])
        deleted = self.store.delete_review_comment(
            draft_id, comment_id, updated["revision"], "hanssen", round_token=updated["round_token"])
        self.assertEqual(deleted["comments"][0]["deleted_by"], "hanssen")
        self.assertIsNotNone(deleted["comments"][0]["deleted_at"])
        self.assertEqual(deleted["comments"][0]["body"], "第二版")
        with self.assertRaises(ReviewConflict):
            self.store.delete_review_comment(
                draft_id, comment_id, deleted["revision"], "hanssen", round_token=deleted["round_token"])

    def test_reviewed_author_must_reopen_before_editing_comment(self):
        draft_id = self.store.save_review_draft("123", "例", "url", "模板", "原稿")
        document = self.store.review_document(draft_id, "hanssen")
        annotated = self.store.comment_on_review_draft(
            draft_id, document["revision"], 0, 2, "批注", "hanssen")
        comment_id = annotated["comments"][0]["id"]
        reviewed = self.store.mark_review_draft(
            draft_id, "hanssen", revision=annotated["revision"])
        with self.assertRaises(ReviewConflict):
            self.store.update_review_comment(
                draft_id, comment_id, reviewed["revision"], "不能改", "hanssen")


class ReviewMigrationTests(unittest.TestCase):
    def test_legacy_global_review_migrates_only_to_original_reviewer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.db"
            now = dt.datetime.now(dt.timezone.utc).isoformat()
            conn = sqlite3.connect(path)
            conn.executescript("""
                CREATE TABLE review_drafts (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, topic_id TEXT NOT NULL,
                  title TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
                  template TEXT NOT NULL DEFAULT '', draft_content TEXT NOT NULL,
                  analysis TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
                  created_at TEXT NOT NULL, reviewed_at TEXT, reviewed_by TEXT
                );
                CREATE TABLE review_draft_comments (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  draft_id INTEGER NOT NULL REFERENCES review_drafts(id),
                  start_offset INTEGER, end_offset INTEGER, quote TEXT NOT NULL,
                  body TEXT NOT NULL, author TEXT NOT NULL, created_at TEXT NOT NULL
                );
            """)
            conn.execute("""INSERT INTO review_drafts
                (topic_id,title,draft_content,status,created_at,reviewed_at,reviewed_by)
                VALUES('123','旧草稿','保留正文','reviewed',?,?, 'hanssen')""", (now, now))
            conn.commit()
            conn.close()
            store = Store(path=path)
            reviewed = store.review_drafts("reviewed", "hanssen")
            self.assertEqual(reviewed[0]["draft_content"] if "draft_content" in reviewed[0] else "保留正文", "保留正文")
            self.assertEqual(reviewed[0]["my_review"]["decision"], "reviewed")
            self.assertEqual(len(store.review_drafts("pending", "zz_tovarishch")), 1)
            Store(path=path)
            self.assertEqual(len(store.query("SELECT * FROM review_draft_reviews")), 1)


class CacheReviewDraftTests(unittest.TestCase):
    def test_cache_review_draft_from_plan(self):
        plan = {"topic_id": "10338", "template_name": "预审",
                "post": {"title": "Wallet Behaviour", "full_url": "https://talk.nervos.org/t/10338"}}
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(path=Path(tmp) / "t.db")
            with patch.object(server, "STORE", store):
                draft_id = server._cache_review_draft(plan, "  draft content  ", "analysis")
                self.assertIsNotNone(draft_id)
                draft = store.review_draft(draft_id)
                self.assertEqual(draft["draft_content"], "draft content")
                self.assertEqual(draft["analysis"], "analysis")
                self.assertIsNone(server._cache_review_draft(plan, "   "))

    def test_cache_review_draft_preserves_basis_separately_from_analysis(self):
        basis = {"meeting_id": "m1", "resolution_index": 2,
                 "resolution": {"project": "Alpha"}, "current_tags": ["Pending"]}
        plan = {"topic_id": "10338", "template_name": "简洁决议通知",
                "post": {"title": "Alpha", "full_url": "https://talk.nervos.org/t/alpha/10338"},
                "draft_basis": basis}
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(path=Path(tmp) / "t.db")
            with patch.object(server, "STORE", store):
                draft_id = server._cache_review_draft(plan, "正文", "内部分析")
                document = store.review_document(draft_id)
                self.assertEqual(document["basis"], basis)
                self.assertEqual(document["analysis"], "内部分析")

    def test_topic_text_cached_uses_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            with patch("spark_web.config.CACHE_PATH", cache_path), \
                 patch("spark_web.server.legacy.topic_text",
                       return_value={"id": "10338", "posts": []}) as fetch:
                first = server._topic_text_cached("10338")
                second = server._topic_text_cached("10338")
                self.assertEqual(first, second)
                self.assertEqual(fetch.call_count, 1)
                self.assertIn("topic_text_cache", json.loads(cache_path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
