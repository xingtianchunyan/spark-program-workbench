"""Four isolated committee sessions against public CellCat and Tranfr captures."""
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import test_lifecycle_replay as replay
from spark_web import backups, forum_intake, review_references, review_thread, storage


HOST, A, B, C = replay.HOST, replay.A, replay.B, replay.C
CELL, WEEK = replay.cell.TOPIC, replay.cell.WEEK
PAY = "30/payment"
THREAD = "/api/meeting-items/thread"


def select(page, size=16):
    row, = page["posts"]
    return dict(topic_id=page["topic_id"], floor=row["floor"], revision=row["revision"],
                post_id=row["post_id"], start=0, end=min(size, len(row["text"])))


def link(page, *refs):
    return dict(reference_context=page["reference_context"], references=list(refs))


class ReviewReferences(unittest.TestCase):
    def setUp(self):
        run = replay.LifecycleReplay()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.f, self.m = run.f, run.m
        self.f.call(HOST, replay.cell.REFRESH, replay.cell.SUBJECT)

    def page(self, who=A, floor=22, subject="primary", week=WEEK, extra="", code=200):
        return self.f.call(who, f"{THREAD}?topic_id={self.m.topic}&week={week}&floor={floor}"
                                f"&subject={subject}{extra}", code=code)

    def write(self, who, code=200, *, view=None, note="我的独立评审", **kw):
        view = view or self.m.view(who)
        submit = dict(topic_id=self.m.topic, week=WEEK, number=view["number"], material=view["material"], note=note)
        submit.update(kw)
        return self.f.call(who, replay.cell.OPINIONS, submit, code)

    def payment(self, who):
        return replay.matters.subject(self.m.view(who), "payment", 30)

    def pay(self, who, code=200, **kw):
        item = self.payment(who)
        return self.m.act(who, "vote", item, code, id=PAY, note="模拟资金意见", **kw)

    def rows(self):
        with self.f.store.read_snapshot() as db:
            return list(db.iterdump())

    def edit(self, hidden=False):
        post = self.f.topic["post_stream"]["posts"][21]
        self.f.when = "2026-12-29T10:00:00+00:00" if hidden else "2026-12-29T09:00:00+00:00"
        post.update(hidden=hidden, cooked="模拟不同的委员会原文", updated_at=self.f.when)
        forum_intake.capture(self.f.store, {"id": int(CELL)}, self.f.topic, self.f.when)

    def test_primary_and_liaison_history_legacy_and_explicit_clear(self):
        a, b, host = self.page(A), self.page(B), self.page(HOST)
        self.assertEqual(a["reference_capabilities"]["offsets"], "unicode_code_points")
        original = select(a)
        refs = link(a, original, select(self.page(A, 23)))
        stale = self.m.view(A)
        self.write(A, decision="通过并结项", review_scene="final", **refs)
        self.write(HOST, decision="通过并结项", review_scene="final", code=403, **link(host, select(host)))
        self.write(HOST, **link(host, select(host)))
        self.write(B, **link(b, select(b)))
        self.write(A, code=409, view=stale, **refs)
        self.write(A, code=409, **refs)
        frozen = self.rows()
        for member in (A, B, C, HOST):
            page = self.page(member)
            entries = {r["username"]: r for r in page["reference_reviews"]}
            self.assertEqual(set(entries), {A, B, HOST})
            row = entries[A]
            self.assertEqual([ref["floor"] for ref in row["references"]], [22, 23])
            self.assertEqual(row["references"][0]["text"], a["posts"][0]["text"][:16])
            self.assertFalse(row["needs_confirmation"])
        self.assertEqual(frozen, self.rows())
        old = row["id"]
        view = self.write(A, note="只补充留言")
        self.assertEqual(view["votes"], {"通过并结项": 1})
        self.assertNotIn(row["references"][0]["text"], json.dumps(view, ensure_ascii=False))
        saved = self.page(A)
        self.assertEqual(len(next(r for r in saved["reference_reviews"] if r["username"] == A)["references"]), 2)
        self.write(A, **link(saved))
        cleared = self.page(A, extra="&reference_revision=" + old)
        self.assertEqual(next(r for r in cleared["reference_reviews"] if r["username"] == A)["references"], [])
        self.assertEqual(cleared["reference_record"]["references"], row["references"])
        self.page(A, week="2026-12-16", extra="&reference_revision=" + old, code=404)
        self.assertFalse(self.page(A, week="2026-12-16")["reference_reviews"])
        with self.f.store.read_snapshot() as db:
            raw = list(review_references._records(db, CELL, WEEK))
            self.assertEqual(len(raw), 5)
            self.assertNotIn("只补充留言", str(raw))
            self.assertNotIn(row["references"][0]["text"], str(raw))
        self.m.no_formal_decision()

    def test_edited_quote_must_be_confirmed_by_same_owner_then_hidden(self):
        first = self.page()
        ref = select(first)
        self.write(A, **link(first, ref))
        self.edit()
        changed = self.page()
        row, = changed["reference_reviews"]
        quote, = row["references"]
        self.assertEqual((quote["status"], quote["text"]), ("changed", first["posts"][0]["text"][:16]))
        self.assertTrue(row["needs_confirmation"])
        self.write(A, code=409, **link(changed, ref))
        self.write(B, code=409, reference_confirmations=[quote["current_revision"]], **link(self.page(B), ref))
        self.write(A, reference_confirmations=[quote["current_revision"]], **link(changed, ref))
        self.assertFalse(self.page()["reference_reviews"][0]["needs_confirmation"])
        self.edit(hidden=True)
        for member in (A, B, C, HOST):
            view = self.page(member, extra="&reference_revision=" + row["id"])
            for entry in [view["reference_record"], *view["reference_reviews"]]:
                self.assertEqual(entry["references"], [dict(status="unavailable", reason="来源当前不可见")])
            self.assertNotIn(quote["text"], str(view))
            self.assertNotIn(quote["revision"], str(view))
        self.write(A, code=409, **link(self.page(), ref))
        self.write(A, **link(self.page()))
        self.assertFalse(self.page()["reference_reviews"][0]["references"])

    def test_loaned_context_malformed_link_and_no_opinion_rejected_before_write(self):
        page = self.page()
        ref = select(page)
        before = self.rows()
        self.write(B, code=409, **link(page, ref))
        self.write(A, code=400, note="", **link(page, ref))
        self.write(A, code=400, references=[ref])
        self.write(A, code=400, reference_context=page["reference_context"])
        self.write(A, code=400, **link(page, dict(ref, username="fake")))
        self.write(A, code=409, **link(page, dict(ref, topic_id="10644")))
        self.write(A, code=409, **link(page, dict(ref, revision="0" * 64)))
        self.write(A, code=409, **link(page, dict(ref, floor=23)))
        self.write(A, code=409, **link(page, ref), material="")
        self.assertEqual(self.rows(), before)
        with self.f.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE forum_username=?", (A,))
        self.page(A, code=403)
        self.write(A, view=self.m.view(B), code=403, **link(page, ref))

    def test_same_floor_delivery_and_payment_keep_ballots_amounts_and_links_separate(self):
        self.m.load_tranfr()
        main = self.page(A, 30)
        ask = self.page(A, 30, PAY)
        quote = select(ask)
        self.assertNotEqual(main["reference_context"], ask["reference_context"])
        self.pay(A, 409, **link(main, quote))
        self.write(A, code=409, **link(ask, quote))
        self.pay(A, decision="同意拨款", suggested_amount="120", suggested_currency="CKB", **link(ask, quote))
        self.assertEqual(self.page(A, 30)["reference_reviews"], [])
        self.pay(A)
        self.pay(B, **link(self.page(B, 30, PAY), quote))
        self.pay(HOST, **link(self.page(HOST, 30, PAY), quote))
        self.pay(C, 409, **link(ask, quote))
        payment = self.payment(C)
        self.assertEqual(payment["votes"], {"同意拨款": 1})
        self.assertEqual(next(r for r in payment["items"] if r["username"] == A)["suggested_amount"], "120")
        self.assertEqual(len(self.page(C, 30, PAY)["reference_reviews"]), 3)
        self.assertFalse(self.m.view(C)["votes"])
        self.pay(A, **link(self.page(A, 30, PAY)))
        self.assertEqual(self.payment(A)["votes"], {"同意拨款": 1})
        self.m.no_formal_decision()

    def test_legacy_note_patch_never_reconfirms_changed_payment(self):
        posts = replay.matters.tranfr_posts()
        self.m.load_tranfr(posts)
        ask = self.page(A, 30, PAY)
        self.pay(A, decision="同意拨款", suggested_amount="120", suggested_currency="CKB", **link(ask, select(ask)))
        self.f.when = "2026-12-29T08:00:00+00:00"
        posts[-1].update(updated_at=self.f.when, cooked=posts[-1]["cooked"] + " 新增申请 200 CKB")
        self.m.act(C, "discover", self.m.view(C)["matters"])
        self.pay(A)
        payment = self.payment(B)
        self.assertFalse(payment["votes"])
        self.assertTrue(payment["items"][0]["needs_review"])
        self.assertTrue(self.page(B, 30, PAY)["reference_reviews"][0]["needs_confirmation"])

    def test_merge_keeps_history_and_note_edit_is_not_a_new_decision(self):
        self.write(A, decision="通过并结项", review_scene="final")
        self.f.when = "2026-12-29T08:00:00+00:00"
        view = self.m.act(A, "propose", self.m.view(A)["matters"], kind="milestone", floor=23)
        item = replay.matters.subject(view, "milestone")
        old = self.page(A, 23, item["id"])
        self.m.act(A, "vote", item, id=item["id"], decision="通过评审", note="独立评审",
                   **link(old, select(old)))
        source, = self.page(A, 23, item["id"])["reference_reviews"]
        self.f.when = "2026-12-29T09:00:00+00:00"
        self.m.act(HOST, "merge", self.m.view(HOST)["matters"], id=item["id"], target="23/final")
        self.f.when = "2026-12-29T10:00:00+00:00"
        read = self.page(C, 23, extra="&reference_revision=" + source["id"])
        self.assertEqual(read["reference_record"], source)
        self.assertFalse(read["reference_reviews"])
        edited = self.write(A, note="补充说明，不是新的表态")
        self.assertTrue(replay.matters.subject(edited, "final")["merged_reviews"][0]["needs_review"])
        self.f.when = "2026-12-29T11:00:00+00:00"
        confirmed = self.write(A, decision="待补充说明", review_scene="final")
        self.assertFalse(replay.matters.subject(confirmed, "final")["merged_reviews"][0]["needs_review"])

    def test_restored_backup_keeps_current_and_historical_locator(self):
        page = self.page(A)
        self.write(A, **link(page, select(page)))
        old = self.page(A)["reference_reviews"][0]["id"]
        self.write(A, **link(self.page(A)))
        self.write(A, note="仅补留言")
        view = self.page(B, extra="&reference_revision=" + old)
        self.assertEqual(len(view["reference_history"]), 2)
        self.assertFalse(view["reference_reviews"][0]["references"])
        root = self.f.store.path.parent
        restored = Path(self.enterContext(TemporaryDirectory())) / "copy"
        with backups.snapshot(self.f.store, root, root / "knowledge") as archive:
            backups.inspect_archive(archive, restored)
        for _ in range(2):
            database = storage.Store(restored / "spark_workbench.db")
            with database.read_snapshot() as conn:
                copy = review_thread.query(conn, f"topic_id={CELL}&week={WEEK}&floor=22&subject=primary"
                                           f"&reference_revision={old}", B)
            self.assertEqual(copy["reference_record"], view["reference_record"])
            self.assertEqual(copy["reference_reviews"], view["reference_reviews"])

    def test_rollback_after_link_insert_rejects_both_records(self):
        page = self.page()
        with self.f.store.transaction() as db:
            db.execute("""CREATE TRIGGER stop_ballot BEFORE INSERT ON meeting_opinions
                          BEGIN SELECT RAISE(ABORT,'simulated conflict'); END;""")
        before = self.rows()
        with self.assertRaises(sqlite3.IntegrityError):
            self.f.store.save_meeting_opinion(CELL, WEEK, A, None, "回滚验证", references=link(page, select(page)))
        self.assertEqual(self.rows(), before)
        self.assertFalse(self.page()["reference_reviews"])
