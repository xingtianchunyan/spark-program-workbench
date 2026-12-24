"""Real HTTP + SQLite review flows. The AI provider is replaced by an offline fixture."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from spark_web import comment_rewrite, server
from spark_web.storage import Store

APPLY = "/api/drafts/comment/apply"
TEXT = "Hi 🌱,\n\nSame. Same.\n\nBest,\nCommittee"


class SuggestionFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "review.db")
        self.draft_id = self.store.save_review_draft("123", "Test", "", "reply", TEXT)
        members = [("liaison", "xingtianchunyan", "operator"), ("one", "Hanssen", "viewer"),
                   ("two", "zz_tovarishch", "viewer"), ("alias", "hanssen", "operator")]
        with self.store.transaction() as conn:
            for user, member, role in members:
                conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                             (user, "unused", role, member, 1, server.utcnow()))
                conn.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                             (server._team_token_hash(user), user, "csrf", "9999-01-01", server.utcnow()))
        for p in (patch.object(server, "STORE", self.store), patch.object(server, "TEAM_MODE", True),
                  patch.object(server, "WALLET_ONLY_LOGIN", False),
                  patch.object(server.legacy, "load_data", return_value={"meetings": []}),
                  patch.object(server.project_tracking, "load", return_value={})):
            p.start()
            self.addCleanup(p.stop)
        web = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        worker = threading.Thread(target=web.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        self.base = f"http://127.0.0.1:{web.server_port}"

    def call(self, user, path, payload=None, *, status=200, csrf="csrf"):
        request = urllib.request.Request(self.base + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json", "X-CSRF-Token": csrf,
                     "Cookie": "spark_session=" + user})
        try:
            response = urllib.request.urlopen(request, timeout=6)
        except urllib.error.HTTPError as e:
            response = e
        with response:
            value = json.load(response)
            self.assertEqual(response.status, status, value.get("error", "unexpected status"))
            return value

    def item(self, user="one"):
        return self.call(user, f"/api/drafts/item?id={self.draft_id}&proposal=0")

    def note(self, user="one", quote="Same.", suggestion="Different.", kind="replace"):
        doc = self.item(user)
        start = doc["draft_content"].rindex(quote)
        return self.call(user, "/api/drafts/comment", dict(id=self.draft_id, revision=doc["revision"],
                          start=start, end=start+len(quote), body=suggestion, kind=kind))

    def payload(self, doc, index=0, **extra):
        note = doc["comments"][index]
        data = {k: doc[k] for k in ("id", "revision", "round_token", "decision_stamp")}
        return dict(data, comment_id=note["id"], kind=note["kind"], manual=False) | extra

    def test_peer_replaces_only_selected_duplicate_and_keeps_review_history(self):
        self.note()
        doc = self.note("two", "Committee", "Everyone")
        self.store.mark_review_draft(self.draft_id, "two")
        doc = self.item("liaison")
        self.store.set_review_approval(self.draft_id, "liaison", doc["revision"], True, round_token=doc["round_token"])
        doc = self.item("two")
        self.assertTrue(doc["comments"][0]["can_adopt"])
        self.assertFalse(doc["comments"][1]["can_adopt"])
        data = self.payload(doc)
        with patch.object(comment_rewrite, "rewrite", side_effect=AssertionError("unwanted AI")):
            updated = self.call("two", APPLY, data)
            self.call("two", APPLY, data, status=409)
        self.assertEqual(updated["draft_content"], TEXT.replace("Same. Same.", "Same. Different."))
        self.assertTrue(updated["modified"])
        self.assertEqual(updated["viewer_status"], "reviewed")
        self.assertEqual(updated["approvals"], [])
        self.assertEqual(updated["reviewers"], ["zz_tovarishch"])
        a, b = updated["comments"]
        self.assertEqual((a["applied_quote"], a["applied_text"], a["handled_by"]), ("Same.", "Different.", "two"))
        self.assertEqual(updated["draft_content"][b["start_offset"]:b["end_offset"]], "Committee")
        self.assertEqual(len(self.store.query("SELECT * FROM audit_events WHERE action='review_comment_applied'")), 1)
        self.call("one", "/api/drafts/comment/delete",
                  dict(id=self.draft_id, revision=updated["revision"], comment_id=a["id"]), status=409)
        nxt = self.call("liaison", "/api/drafts/round", self.payload(updated))
        self.assertEqual((nxt["round_number"], nxt["modified"], nxt["reviewers"]), (2, False, []))
        self.assertEqual(self.item("two")["viewer_status"], "pending")
        old = Store(self.store.path).review_document(self.draft_id)["history"][0]
        self.assertEqual((old["content"], old["final"]), (TEXT, updated["draft_content"]))
        self.assertEqual(old["comments"][0]["applied_text"], "Different.")

    def test_contradictory_decision_does_not_apply_or_mutate_the_review(self):
        fixed = "The committee has approved M2."
        basis = {"resolution": {"decision": "通过评审"}, "draft_context": {"fixed_decision": fixed}}
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET draft_content=?,basis_json=? WHERE id=?",
                         (fixed + "\n\nPlease share a video.", json.dumps(basis), self.draft_id))
        self.note(quote="approved", suggestion="rejected")
        self.note(quote="Please share a video.", suggestion="简化", kind="rewrite")
        doc = self.item("two")
        self.assertIn("待核对", self.call("two", APPLY, self.payload(doc), status=400)["error"])
        with patch.object(comment_rewrite, "_model", return_value="The funds have been transferred."):
            self.assertIn("待核对", self.call("two", APPLY, self.payload(doc, 1), status=400)["error"])
        after = self.item("two")
        for key in ("round_token", "revision", "basis", "draft_content", "comments"):
            self.assertEqual(doc[key], after[key])

    def test_permissions_mode_and_stale_protection(self):
        doc = self.note()
        data = self.payload(doc)
        for author in ("one", "alias", "missing"):
            self.call(author, APPLY, data, status=403)
        self.call("two", APPLY, data, csrf="", status=403)
        self.call("two", APPLY, dict(data, manual=True), status=403)
        for override in ({"kind": "rewrite"}, {"body": "forged"}, {"start": 1}, {"manual": "false"}):
            self.call("two", APPLY, data | override, status=400)
        self.call("liaison", "/api/drafts/comment/resolve", dict(data, disposition="已采纳"), status=409)
        self.call("two", APPLY, dict(data, decision_stamp="stale"), status=409)
        self.call("one", "/api/drafts/comment/update", dict(data, body="new", kind="rewrite"))
        self.call("two", APPLY, data, status=409)
        self.assertEqual(self.item()["draft_content"], TEXT)

    def test_overlap_requires_manual_choice_and_preserves_alternatives(self):
        self.note()
        self.note("two", "Same. Same.", "Alternate.")
        doc = self.item("liaison")
        first, second = doc["comments"]
        self.assertEqual(first["overlap_ids"], [second["id"]])
        self.assertTrue(first["can_manual"])
        self.call("two", APPLY, self.payload(doc), status=409)
        updated = self.call("liaison", APPLY, self.payload(doc, 1, manual=True, body="Combined."))
        a, b = updated["comments"]
        self.assertEqual((a["disposition"], a["superseded_by"]), ("已被替代", b["id"]))
        self.assertEqual((b["body"], b["applied_text"], b["applied_manually"]), ("Alternate.", "Combined.", 1))
        self.assertIn("Combined.", updated["draft_content"])
        self.assertFalse(any(c["can_manual"] for c in updated["comments"]))
        info = server._records()["records"][0]["drafts"][0]
        self.assertEqual((info["unresolved"], info["modified"]), (0, True))

    def test_rewrite_is_atomic_on_provider_failure_and_late_concurrent_activity(self):
        doc = self.note(kind="rewrite", suggestion="更礼貌")
        data = self.payload(doc)
        with patch.object(comment_rewrite, "rewrite", side_effect=ValueError("模型不可用")):
            self.call("two", APPLY, data, status=400)
        self.assertEqual(self.item()["round_token"], data["round_token"])
        def change_while_generating(document, comment):
            self.store.comment_on_review_draft(self.draft_id, document["revision"], 0, 2, "other", "one")
            return "New wording."
        with patch.object(comment_rewrite, "rewrite", side_effect=change_while_generating):
            self.call("two", APPLY, data, status=409)
        latest = self.item("two")
        self.assertEqual(latest["draft_content"], TEXT)
        self.assertIsNone(latest["comments"][0]["disposition"])
        with patch.object(comment_rewrite, "_model", return_value="Kindly confirm.") as model:
            result = self.call("two", APPLY, self.payload(latest))
        model.assert_called_once()
        self.assertEqual(result["draft_content"], TEXT.replace("Same. Same.", "Same. Kindly confirm."))
        self.assertEqual(result["comments"][0]["applied_instruction"], "更礼貌")

    def test_explicit_manual_reselection_and_published_lock(self):
        doc = self.note("liaison", "Hi 🌱,", "Hello,", "note")
        self.store.edit_review_draft(self.draft_id, doc["revision"], "Dear all,\n\nSame.", actor="one")
        doc = self.item("liaison")
        self.assertIsNone(doc["comments"][0]["start_offset"])
        data = self.payload(doc, kind="replace", manual=True, start=0, end=9, quote="Dear all,")
        self.call("liaison", APPLY, dict(data, quote="outdated"), status=409)
        result = self.call("liaison", APPLY, data)
        self.assertEqual(result["draft_content"], "Hello,\n\nSame.")
        self.assertEqual(result["comments"][0]["applied_quote"], "Dear all,")
        self.note(quote="Same.")
        self.store.mark_review_draft(self.draft_id, "liaison")
        self.store.set_draft_publication(self.draft_id, result["revision"], "liaison",
                                         dict(id=100, post_number=2, url="https://talk.nervos.org/t/123/2", created_at=""))
        published = self.item("liaison")
        self.assertFalse(published["comments"][1]["can_manual"])
        self.call("liaison", APPLY, self.payload(published, 1, manual=True), status=409)

    def test_manual_full_draft_over_4000_chars_and_legacy_anchor(self):
        raw = "🌱 " + ("早上好\n" * 1300) + "[[/basis]]\n\nEnd."
        with self.store.transaction() as db:
            db.execute("UPDATE review_drafts SET draft_content=? WHERE id=?", (raw, self.draft_id))
        body = self.item()["draft_content"]
        doc = self.note("liaison", body, "New. " * 900)
        self.assertEqual(doc["comments"][0]["quote"], body)
        result = self.call("liaison", APPLY, self.payload(doc, manual=True))
        self.assertEqual(result["draft_content"], "New. " * 900)
        self.assertEqual(result["round_base"], body)

    def legacy_accept(self, doc, index=0):
        self.store.change_round(self.draft_id, doc["round_token"], "two",
                                comment_id=doc["comments"][index]["id"], disposition="已采纳")
        return self.item("liaison")

    def test_legacy_accepted_amount_requires_liaison_confirmation_and_preserves_basis(self):
        text = "Hi 🌱,\n\nGrant for **sample** at **$500, paid in CKB**."
        basis = {"resolution": {"budget": "500"}, "draft_context": {"materials": {"ckb_price_usd": "0.001"}}}
        with self.store.transaction() as db:
            db.execute("UPDATE review_drafts SET draft_content=?,basis_json=? WHERE id=?",
                       (text, json.dumps(basis), self.draft_id))
        old = self.legacy_accept(self.note("liaison", "$500,", "400", "note"))["comments"][0]
        self.store.mark_review_draft(self.draft_id, "two")
        doc = self.item("liaison")
        self.store.set_review_approval(self.draft_id, "two", doc["revision"], True, round_token=doc["round_token"])
        # Simulate an existing database upgrade. Loading the document must not replay the edit.
        with self.store.transaction() as db:
            db.execute("ALTER TABLE review_draft_comments DROP COLUMN legacy_handled_by")
            db.execute("ALTER TABLE review_draft_comments DROP COLUMN legacy_handled_at")
        Store(self.store.path)
        doc = self.item("liaison")
        self.assertTrue(doc["comments"][0]["legacy_accepted"])
        self.assertTrue(doc["comments"][0]["can_manual"])
        self.assertTrue(doc["comments"][0]["can_confirm_usd"])
        self.assertEqual(server._records()["records"][0]["drafts"][0]["unresolved"], 1)
        change = doc["comments"][0]["usd_change"]
        self.assertEqual(change, {"before": "$500", "after": "$400", "replacement": "$400,"})
        data = self.payload(doc, kind="replace", manual=True, body="400")
        self.assertEqual(self.call("liaison", APPLY, data, status=409)["usd_change"], change)
        self.call("liaison", APPLY, data | {"usd_confirmation": True}, status=409)
        self.call("liaison", APPLY, data | {"kind": "rewrite"}, status=400)
        self.call("two", APPLY, data | {"usd_confirmation": change}, status=403)
        self.call("one", APPLY, self.payload(doc, kind="replace"), status=409)
        self.call("liaison", "/api/drafts/comment/delete", data, status=409)
        self.call("liaison", "/api/drafts/comment/update", data, status=409)
        confirmed = data | {"usd_confirmation": change}
        revised = self.call("liaison", APPLY, confirmed | {"body": "450"}, status=409)
        self.assertEqual(revised["usd_change"]["replacement"], "$450,")
        self.assertEqual(self.item()["draft_content"], text)
        self.assertEqual(self.item()["round_token"], doc["round_token"])
        with patch.object(comment_rewrite, "_model", side_effect=AssertionError("unexpected AI")):
            updated = self.call("liaison", APPLY, confirmed)
        self.assertEqual(updated["draft_content"], text.replace("$500,", "$400,"))
        self.assertEqual(updated["basis"], basis)
        self.assertFalse(updated["approvals"])
        self.assertTrue(updated["modified"])
        self.assertEqual(updated["reviewers"], ["zz_tovarishch"])
        self.assertEqual(server._records()["records"][0]["drafts"][0]["unresolved"], 0)
        result = updated["comments"][0]
        self.assertEqual((result["applied_text"], result["handled_by"]), ("$400,", "liaison"))
        self.assertEqual((result["legacy_handled_by"], result["legacy_handled_at"]), ("two", old["handled_at"]))
        self.assertFalse(result["legacy_accepted"] or result["can_manual"] or result["can_adopt"])
        self.call("liaison", APPLY, confirmed, status=409)
        self.call("liaison", APPLY, self.payload(updated, kind="replace", manual=True), status=409)
        next_doc = self.call("liaison", "/api/drafts/round", self.payload(updated))
        self.assertFalse(next_doc["comments"])
        archived = next_doc["history"][0]["comments"][0]
        self.assertEqual((archived["legacy_handled_by"], archived["applied_quote"]), ("two", "$500,"))

    def test_new_usd_suggestion_cannot_be_applied_by_peer_or_unrelated_admin(self):
        self.store.edit_review_draft(self.draft_id, self.item()["revision"], "Grant: $500.", "one")
        self.note("one", "500", "400", "replace")
        with self.store.transaction() as db:
            db.execute("UPDATE users SET role='administrator' WHERE username='two'")
        peer = self.item("two")
        note = peer["comments"][0]
        self.assertFalse(note["can_adopt"] or note["can_manual"] or note["can_confirm_usd"])
        data = self.payload(peer, usd_confirmation=note["usd_change"])
        self.call("two", APPLY, data, status=403)
        self.call("two", APPLY, data | {"manual": True}, status=403)
        updated = self.call("liaison", APPLY, data | {"manual": True})
        self.assertEqual(updated["draft_content"], "Grant: $400.")

    def test_legacy_rewrite_overlaps_and_manual_resolution(self):
        self.legacy_accept(self.note("one", "Same.", "委婉一点", "note"))
        self.note("two", "Same. Same.", "Other.")
        doc = self.item("liaison")
        self.assertEqual(doc["comments"][0]["overlap_ids"], [doc["comments"][1]["id"]])
        self.assertFalse(any(c["can_adopt"] for c in self.item("one")["comments"]))
        self.store.mark_review_draft(self.draft_id, "liaison")
        doc = self.item("liaison")
        with patch.object(comment_rewrite, "_model", return_value="Please confirm."):
            applied = self.call("liaison", APPLY, self.payload(doc, kind="rewrite", manual=True))
        self.assertEqual(applied["draft_content"], TEXT.replace("Same. Same.", "Same. Please confirm."))
        self.assertEqual(applied["comments"][1]["disposition"], "已被替代")
        self.assertEqual(applied["comments"][0]["legacy_handled_by"], "two")
        self.assertEqual(applied["viewer_status"], "reviewed")

    def test_reselected_legacy_amount_must_match_the_new_selection(self):
        doc = self.legacy_accept(self.note("liaison", "Same.", "400", "note"))
        self.store.edit_review_draft(self.draft_id, doc["revision"], "Budget $500, paid in CKB.", "one")
        doc = self.item("liaison")
        c = doc["comments"][0]
        self.assertTrue(c["can_manual"])
        self.assertIsNone(c["start_offset"])
        data = self.payload(doc, manual=True, kind="replace")
        self.call("liaison", APPLY, data, status=409)
        data.update(start=7, end=12, quote="$500,")
        preview = self.call("liaison", APPLY, data, status=409)["usd_change"]
        self.assertEqual(preview["replacement"], "$400,")
        data["usd_confirmation"] = preview
        self.call("liaison", APPLY, data | {"start": 8, "end": 11, "quote": "500"}, status=409)
        applied = self.call("liaison", APPLY, data)
        self.assertEqual(applied["draft_content"], "Budget $400, paid in CKB.")

    def completion(self, *, correction=False, report=False):
        # Archived two-paragraph notice from before post-completion requests.
        from test_partial_settlement import ROW
        row = dict(ROW, weekly_phase="in_progress")
        if correction:
            row.update(settlement_condition="after", follow_up="修正 H3 的验收结论并补充资金使用明细")
        opening = ("The committee has completed its final review. We have approved the completion "
                   "of Demo based on the accepted portion of the work. No further work is required. "
                   "The unapproved balance of the grant will not be disbursed.")
        payment = "The committee has approved a final payment of 163,962.35294117 CKB (192 USD)."
        fixed = opening + "\n\n" + payment
        ctx = dict(fixed_decision=fixed, kind="report" if report else "reply")
        basis = dict(resolution=row, draft_context=ctx, paragraph_evidence=dict(
            paragraphs=[dict(text=opening, source_ids=["D", "G"]), dict(text=payment, source_ids=["D", "G"])]))
        text = "Hi 🌱,\n\n" + fixed + "\n\nBest,\nTest"
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET draft_content=?,basis_json=? WHERE id=?",
                         (text, json.dumps(basis), self.draft_id))
        self.note("liaison", opening, "请补充两名用户参与了测试", "rewrite")
        return opening, payment, fixed

    def test_protected_preflight_before_provider_and_forbidden_insertions(self):
        opening, _, _ = self.completion()
        doc = self.item("liaison")
        data = self.payload(doc, manual=True)
        with patch.object(comment_rewrite, "_model") as model:
            error = self.call("liaison", APPLY, data, status=400)
            self.assertIn("整段前后", error["error"])
            self.call("two", APPLY, dict(data, manual=False, position="before"), status=403)
            self.call("liaison", APPLY, dict(data, position="partial"), status=400)
            self.call("liaison", APPLY, dict(data, position="after", body="内部备注：不可发送"), status=400)
            model.assert_not_called()
        for bad in ("$500", "We have paid you.", "All deliverables were accepted.",
                    "We have approved the project.", "Please correct the report before payment.",
                    "Internal only\nPrivate", "Two paragraphs.\n\nExtra.", opening):
            with self.subTest(bad=bad):
                self.call("liaison", APPLY, dict(data, kind="replace", position="after", body=bad), status=400)
                with patch.object(comment_rewrite, "_model", return_value=bad):
                    self.call("liaison", APPLY, dict(data, position="before"), status=400)
        self.assertEqual(self.item("liaison"), doc)
        self.assertFalse(self.store.query("SELECT * FROM audit_events WHERE action='review_comment_applied'"))

    def test_insert_around_entire_notice_preserves_overlaps_and_detaches_crossing_notes(self):
        opening, payment, fixed = self.completion()
        self.note("two", "Demo", "Name")
        self.note("two", "192 USD).", "Verify")
        self.note("two", "USD).\n\nBest,", "Crosses insertion")
        self.note("two", "Best,", "Regards,")
        doc = self.item("liaison")
        reason = "Two participants tested the payment flow."
        with patch.object(comment_rewrite, "_model", return_value=reason) as model:
            result = self.call("liaison", APPLY, self.payload(doc, manual=True, position="after"))
        prompt = model.call_args.args[0]
        self.assertIn(opening, prompt)
        self.assertNotIn("192 USD", prompt)
        self.assertNotIn("Crosses insertion", prompt)
        self.assertEqual(result["draft_content"], doc["draft_content"].replace(fixed, fixed + "\n\n" + reason))
        self.assertEqual(doc["basis"], result["basis"])
        self.assertEqual(result["comments"][0]["applied_kind"], "after-rewrite")
        self.assertEqual(result["comments"][0]["applied_text"], reason)
        self.assertIsNone(result["comments"][3]["start_offset"])
        self.assertTrue(all(not note["disposition"] for note in result["comments"][1:]))
        data = self.payload(result, 2, manual=True, position="before", body="One device was available.")
        updated = self.call("liaison", APPLY, data)
        self.assertIn("One device was available.\n\n" + fixed, updated["draft_content"])
        for i in (0, 1, 2, 4):
            note = updated["comments"][i]
            self.assertEqual(updated["draft_content"][note["start_offset"]:note["end_offset"]], note["quote"])

    def test_exact_reversible_wording_preserves_amount_and_reference(self):
        opening, payment, fixed = self.completion()
        doc = self.item("liaison")
        wording = doc["protected_ranges"][0]["wording"]
        data = self.payload(doc, manual=True, position="wording", body=wording, kind="replace")
        for forged in (wording.replace("Demo", "Demo 2"), wording + " Paid.", wording + "\n\n" + payment):
            self.call("liaison", APPLY, dict(data, body=forged), status=400)
        self.call("liaison", APPLY, dict(data, kind="rewrite"), status=400)
        result = self.call("liaison", APPLY, data)
        revised = wording + "\n\n" + payment
        self.assertEqual(result["draft_content"], doc["draft_content"].replace(fixed, revised))
        self.assertEqual(result["basis"]["draft_context"]["fixed_decision"], revised)
        self.assertEqual(result["basis"]["paragraph_evidence"]["paragraphs"][0]["text"], wording)
        self.assertEqual(result["basis"]["resolution"], doc["basis"]["resolution"])
        for bad in (opening + "\n\n" + revised, fixed + "\n\n" + revised, fixed.replace("192 USD", "193 USD")):
            with self.assertRaises(ValueError):
                self.store.edit_review_draft(self.draft_id, result["revision"], bad, actor="liaison")
        restored = self.store.edit_review_draft(self.draft_id, result["revision"], doc["draft_content"], actor="liaison")
        self.assertEqual(restored["basis"], doc["basis"])

    def test_formal_report_never_offers_or_allows_opening_replacement(self):
        opening, _, _ = self.completion(report=True)
        doc = self.item("liaison")
        self.assertNotIn("wording", doc["protected_ranges"][0])
        self.call("liaison", APPLY, self.payload(doc, manual=True, kind="replace", position="wording",
                  body=opening.replace("has completed", "has now completed")), status=400)

    def test_operator_can_explicitly_correct_old_waiver_and_insert_atomically(self):
        opening, payment, fixed = self.completion(correction=True)
        self.note("two", payment, "Check funding")
        doc = self.item("liaison")
        wording = doc["protected_ranges"][0]["wording"]
        self.assertIn("Please submit the report corrections after closure.", wording)
        data = self.payload(doc, manual=True, position="before", repair_wording=wording)
        reason = "Only two users joined the test."
        with patch.object(comment_rewrite, "_model", return_value=reason) as model:
            self.call("liaison", APPLY, dict(data, repair_wording=wording + " Other."), status=400)
            model.assert_not_called()
            with patch.object(self.store, "_save_review_text", side_effect=ValueError("stop")):
                self.call("liaison", APPLY, data, status=400)
            self.assertEqual(self.item("liaison"), doc)
            result = self.call("liaison", APPLY, data)
        revised = wording + "\n\n" + payment
        self.assertEqual(result["draft_content"], doc["draft_content"].replace(fixed, reason + "\n\n" + revised))
        self.assertEqual(result["basis"]["draft_context"]["fixed_decision"], revised)
        self.assertEqual(result["basis"]["resolution"], doc["basis"]["resolution"])
        self.assertEqual(result["comments"][0]["applied_kind"], "corrected-before-rewrite")
        note = result["comments"][1]
        self.assertEqual(result["draft_content"][note["start_offset"]:note["end_offset"]], payment)
        self.call("liaison", APPLY, data, status=409)
