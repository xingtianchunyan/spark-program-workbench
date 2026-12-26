"""No network. Exercise the actual draft, suggestion and forum-linking transactions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import (execution_replies, first_payment, funding_evidence, legacy, payment_edits, project_tracking,
                       review_publication, review_suggestions, storage)
from spark_web.review_basis import clean_basis_markers
from spark_web.timeline_funding_history import HISTORY
from test_first_payment import WALLET

TOPIC = "11396"
WEEK = "2026-12-16"
TX = "0x" + "f8" * 32
FIRST = dict(first=True, amount="76,923", currency="CKB", percent="20", wallet=WALLET, tx_hash=TX)
PAID = dict(FIRST, amount="61,538.4", tx_hash=HISTORY[TOPIC]["9"]["payment"]["tx_hash"])
SECOND = dict(FIRST, installment="second", first=False, wallet="", update_date="", tx_hash="0x" + "f7" * 32)


def body(payment):
    if payment["first"]:
        return first_payment.BODY.format(**payment)
    return clean_basis_markers(first_payment.later_body(payment))


class PaymentEdits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch.object(project_tracking, "PROJECT_TRACKING_PATH", root / "tracking.json"))
        self.enterContext(patch.object(storage, "DATA_PATH", root / "data.json"))
        self.enterContext(patch.object(legacy, "DATA_PATH", root / "data.json"))
        self.store = storage.Store(root / "test.db")

    def draft(self, payment=FIRST, topic="771", **kw):
        materials = dict(payment=payment, supplement="old transfer " + payment["tx_hash"])
        evidence = dict(sources=dict(PAY=dict(text=payment["tx_hash"]), S1=dict(text=materials["supplement"])),
                        paragraphs=[dict(source_ids=["PAY"], text=body(payment))])
        basis = dict(draft_context=dict(materials=materials), paragraph_evidence=evidence)
        key = self.store.save_review_draft(topic, "Project", "", "打款通知", body(payment),
                                           basis=basis, reply_week=WEEK, **kw)
        return self.store.review_document(key)

    def earlier_draft(self):
        # Create the stale version before the forum transaction had been verified.
        with patch.object(funding_evidence, "rows", return_value={TOPIC: {"funding_notices": {}}}):
            return self.draft(topic=TOPIC)

    def edit(self, doc, text):
        return self.store.edit_review_draft(doc["id"], doc["revision"], text, "liaison")

    def test_only_verified_same_project_canonical_receipt_may_replace_facts(self):
        old = self.earlier_draft()
        text = body(PAID)
        for bad in (text + " Some other terms.", text.replace("20%", "25%"),
                    text.replace("61,538.4", "61,538"), text.replace(WALLET, WALLET[:-1] + "x"),
                    text.replace("first installment", "second installment")):
            with self.subTest(change=bad[:60]), self.assertRaises(ValueError):
                self.edit(old, bad)
        self.assertEqual(old, self.store.review_document(old["id"]))
        changed = self.edit(old, "Hi @alice,\n\n" + text + "\n\nBest,\nCommittee")
        basis = changed["basis"]
        self.assertEqual(changed["round_base"], old["draft_content"])
        self.assertEqual(basis["draft_context"]["materials"], dict(payment=PAID))
        entry, = basis["payment_edits"]
        self.assertEqual((entry["actor"], entry["before"], entry["after"]), ("liaison", FIRST, PAID))
        self.assertTrue(entry["at"])
        self.assertIn(TX, entry["supplement"])
        self.assertNotIn(TX, str(basis["paragraph_evidence"]))
        self.assertIn(PAID["tx_hash"], basis["paragraph_evidence"]["sources"]["PAY"]["url"])

    def test_wording_preserved_but_removing_or_mixing_receipts_rolls_back(self):
        for payment in (FIRST, SECOND):
            draft = self.draft(payment)
            text = body(payment).replace("Please confirm", "Kindly confirm").replace("76,923", "76923")
            edited = self.edit(draft, text)
            self.assertEqual(edited["basis"], draft["basis"])
            for bad in (text.replace("76923", "61538.4"), text.replace("20%", "30%"),
                        text.replace(" CKB", " USDI"), text.replace("has been disbursed", "will be disbursed"),
                        text.replace("has been disbursed", "has not been disbursed"),
                        text.replace(payment["tx_hash"], TX[:-1], 1), text.replace(payment["tx_hash"], ""),
                        text.replace(payment["tx_hash"], PAID["tx_hash"], 1),
                        text.replace("explorer.nervos.org", "other.invalid"),
                        text + " And another 15 CKB.", text + " " + PAID["tx_hash"],
                        text + " 25 USD.", "Thanks!"):
                with self.subTest(payment=payment["first"], text=bad[:55]), self.assertRaises(ValueError):
                    self.edit(edited, bad)
            if payment["wallet"]:
                with self.assertRaises(ValueError):
                    self.edit(edited, text.replace(WALLET, ""))
            self.assertEqual(self.store.review_document(draft["id"])["draft_content"], text)

    def test_later_payment_repair_and_same_transaction_retry(self):
        draft = self.draft(SECOND)
        self.assertEqual(self.draft(SECOND)["id"], draft["id"])
        fixed = dict(SECOND, amount="40,000", tx_hash="0x" + "7d" * 32)
        proof = dict(part="second", amount="40000", percent="20", floor=21)
        with patch.object(funding_evidence, "verified", return_value={fixed["tx_hash"]: proof}):
            corrected = self.edit(draft, body(fixed))
        self.assertEqual(corrected["basis"]["draft_context"]["materials"]["payment"], fixed)
        with self.assertRaises(storage.ReviewConflict):
            self.draft(fixed)

    def test_generation_and_regeneration_respect_ownership(self):
        doc = self.draft()
        with self.assertRaisesRegex(ValueError, "其他项目"):
            self.draft(topic="773")
        foreign = dict(FIRST, tx_hash=HISTORY["11218"]["13"]["payment"]["tx_hash"])
        with self.assertRaisesRegex(ValueError, "其他项目"):
            self.draft(foreign, target_id=doc["id"], target_revision=doc["revision"])
        self.assertEqual(doc, self.store.review_document(doc["id"]))
        self.assertEqual(len(self.store.publication_drafts()), 1)

    def test_confirmed_edit_does_not_duplicate_an_existing_notice(self):
        old = self.earlier_draft()
        self.draft(PAID, TOPIC)
        with self.assertRaises(storage.ReviewConflict):
            self.edit(old, body(PAID))
        self.assertEqual(old, self.store.review_document(old["id"]))
        self.assertEqual(len(self.store.publication_drafts()), 2)

    def test_unstructured_legacy_notice_cannot_be_edited_into_an_unverified_payment(self):
        key = self.store.save_review_draft("772", "Project", "", "reply", body(FIRST))
        doc = self.store.review_document(key)
        with self.assertRaises(ValueError):
            self.edit(doc, body(FIRST).replace("76,923", "40,000"))
        self.assertEqual(doc, self.store.review_document(key))
        ordinary = self.store.save_review_draft("772", "Project", "", "reply", "Thanks for the update.")
        with self.assertRaisesRegex(ValueError, "单独起草"):
            self.edit(self.store.review_document(ordinary), body(FIRST))

    def test_short_settlement_and_report_link_only_to_the_actual_final_payment(self):
        proof = dict(tx_hash=TX, amount="40000", currency="CKB", percent="20%")
        basis = dict(draft_context=dict(settlement_receipt=proof))
        options = dict(grant_usd="400", grant_ckb="200000", paid_ckb="160000", reserved_ckb="0")
        with self.store.transaction() as db:
            for text in (execution_replies.completion_notice("Demo", "40,000 CKB", TX, zh=True),
                         execution_replies.settlement_balance(options, proof)):
                self.assertFalse(payment_edits.validate(db, "772", basis, text, public=payment_edits.fields(text)))
                bad = text.replace("40,000", "41,000")
                with self.assertRaisesRegex(ValueError, "尾款"):
                    payment_edits.validate(db, "772", basis, bad)
                with self.assertRaisesRegex(ValueError, "论坛"):
                    payment_edits.validate(db, "772", basis, text, public=payment_edits.fields(bad))

    def test_suggestion_cannot_change_installment_by_replacing_one_word(self):
        doc = self.draft()
        start = doc["draft_content"].index("first")
        doc = self.store.comment_on_review_draft(doc["id"], doc["revision"], start, start+5, "third",
                                                 "liaison", kind="replace")
        session = dict(username="liaison", forum_username="xingtianchunyan", role="operator")
        data = dict(id=doc["id"], revision=doc["revision"], round_token=doc["round_token"],
                    comment_id=doc["comments"][0]["id"], manual=True, kind="replace", decision_stamp="v1")

        def context(item, user, **kw):
            review_suggestions.decorate(item, user, {})
            return dict(item, decision_stamp="v1")

        with self.assertRaisesRegex(ValueError, "打款通知"):
            review_suggestions.apply(self.store, session, data, context=context, authenticate=lambda: session)
        self.assertEqual(self.store.review_document(doc["id"], "liaison"), doc)

    def test_publication_verifies_actual_forum_fields_and_keeps_only_metadata(self):
        self.enterContext(patch.object(storage, "utcnow", return_value="2026-12-17T00:00:00+00:00"))
        draft = self.draft(PAID, TOPIC)
        doc = self.store.mark_review_draft(draft["id"], "liaison")
        post = dict(id=601, post_number=9, username="liaison", created_at="2026-12-18T00:00:00Z")
        topic = dict(id=int(TOPIC), post_stream=dict(posts=[post]))
        url = review_publication.reply_url(TOPIC, 9)

        def scan():
            return review_publication.scan_publications(self.store, lambda _: topic, {"liaison"})["matched"]

        for fake in (body(PAID).replace("61,538.4", "76,923"),
                     body(PAID).replace("transaction/" + PAID["tx_hash"], "transaction/" + TX),
                     body(PAID).replace("https://explorer.nervos.org/en/transaction/" + PAID["tx_hash"], "https://invalid.test"),
                     body(PAID).replace("20%", "30%"), body(PAID).replace(WALLET, "")):
            post["raw"] = fake
            self.assertEqual(scan(), 0)
            candidate = json.loads(self.store.review_document(doc["id"])["publication_candidates"])[0]
            self.assertEqual(set(candidate), {"id", "post_number", "url", "created_at", "similarity"})
            with patch.object(review_publication, "_request_json", return_value=topic), \
                    patch("spark_web.liaison_corpus.ingest"):
                resolved = review_publication.resolve_reply(url, TOPIC)
            with self.assertRaises(storage.ReviewConflict):
                self.store.set_draft_publication(doc["id"], doc["revision"], "liaison", resolved)
        del post["raw"]
        tx = PAID["tx_hash"]
        md_link = f"[{tx}](https://explorer.nervos.org/en/transaction/{tx})"
        post["cooked"] = body(PAID).replace(md_link, f'<a href="https://explorer.nervos.org/en/transaction/{TX}">{tx}</a>')
        self.assertEqual(scan(), 0)
        post["cooked"] = post["cooked"].replace(TX, tx)
        self.assertEqual(scan(), 1)
        self.assertEqual(self.store.review_document(doc["id"])["published_floor"], 9)

    def test_restore_refuses_duplicate_payment_and_keeps_both_records(self):
        first = self.draft()
        self.store.delete_review_draft(first["id"], first["round_token"])
        second = self.draft()
        archived, = self.store.archived_review_drafts()
        with self.assertRaises(storage.ReviewConflict):
            self.store.restore_review_draft(first["id"], archived["archive_id"], "operator")
        self.assertEqual(self.store.archived_review_drafts(), [archived])
        self.assertEqual(self.store.review_document(second["id"]), second)

    def test_unpublished_legacy_conflict_cannot_be_linked_even_via_metadata_only(self):
        draft = self.draft(PAID, TOPIC)
        draft["basis"]["draft_context"]["materials"]["payment"] = FIRST
        with self.store.transaction() as db:
            db.execute("UPDATE review_drafts SET basis_json=? WHERE id=?", (json.dumps(draft["basis"]), draft["id"]))
        doc = self.store.mark_review_draft(draft["id"], "liaison")
        post = dict(id=600, post_number=9, created_at=WEEK, url=review_publication.reply_url(TOPIC, 9))
        with self.assertRaisesRegex(storage.ReviewConflict, "凭据"):
            self.store.set_draft_publication(doc["id"], doc["revision"], "liaison", post)
        self.assertIsNone(self.store.review_document(draft["id"])["published_post_id"])
