"""Exercise the weekly workflow with real offline first-payment drafts and a temporary store."""
import json
import unittest
from unittest.mock import patch

import test_unified_minutes_api as api
from test_first_payment import FULL, TX, WALLET
from spark_web import (agenda_rounds, execution_funds, execution_signals, first_payment, legacy,
                       live_meeting, mcp_tools, mcp_weekly, panel_details, role_reply_templates, server, weekly_roster)
from spark_web.storage import ReviewConflict, utcnow


WEEK, OLD = api.WEEK, "2026-12-02"


class FirstNoticeFlow(unittest.TestCase):
    def setUp(self):
        f = self.f = api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.store = f.store
        f.app.data["meetings"] = []
        self.enterContext(patch.object(server, "_meeting_week", return_value=WEEK))
        self.enterContext(patch.object(mcp_tools, "current", return_value=WEEK))
        self.enterContext(patch.object(legacy, "save_data", side_effect=f.app.data.update))
        self.enterContext(patch.object(legacy, "applicant_snapshot", return_value={}))
        self.enterContext(patch.object(legacy, "fetch_topic", side_effect=lambda topic: dict(
            id=int(topic), title="Project " + str(topic), tags=["In-Progress"])))
        f.app.tracker.TEMPLATES["周报互动-轻柔提醒"] = dict(template="Reminder")

    def sync(self, topic, stage="in_progress", *, waiting=False):
        card = dict(title="Project " + topic, bucket=stage, latest_op_floor=2)
        with self.store.transaction() as db:
            agenda_rounds.sync(db, WEEK, {topic: card}, [], utcnow())
            update = dict(post_id=topic, latest_op_floor=2 if waiting else 1)
            weekly_roster.capture(db, WEEK, classified={stage: [dict(id=topic, title=card["title"])]},
                                  refreshed=dict(items={stage: [update]}))

    def publish(self, draft, floor):
        doc = self.store.mark_review_draft(draft, api.HOST)
        url = f"https://talk.nervos.org/t/{doc['topic_id']}/{floor}"
        self.store.set_draft_publication(draft, doc["revision"], api.HOST, dict(
            id=7000+draft, post_number=floor, url=url, created_at=doc["reply_week"]+"T11:00:00Z"))

    def grant(self, topic, week=OLD, floor=3):
        grant = dict(confirmed=True, amount="500", ckb_total="200000")
        draft = self.store.save_review_draft(
            topic, "Project " + topic, "", "立项 · 通过", "Grant approved. 500 USD / 200,000 CKB.",
            reply_week=week, basis=dict(draft_context=dict(approval=grant)))
        self.publish(draft, floor)
        return draft

    @staticmethod
    def notice_payload(topic, template=first_payment.GENERAL_NAME):
        note = FULL.replace("首次打款", "首次已打款").replace("76,923", "40,000")
        note = note.replace(TX, "0x" + topic.zfill(64))
        return dict(topic_id=topic, template=template, supplement=note)

    def notice(self, topic, template=first_payment.GENERAL_NAME):
        code, value = self.f.call(api.DRAFT, self.notice_payload(topic, template))
        self.assertEqual(code, 200, value)
        self.assertIn("The first installment (20%, 40,000 CKB) has been disbursed.", value["content"])
        return value["draft_id"]

    def current(self, topic):
        code, records = self.f.call(api.RECORDS)
        self.assertEqual(code, 200, records)
        week = next(g for g in records["weeks"] if g["week"] == WEEK)
        row, = [r for r in week["rows"] if r["topic_id"] == topic and not r["past_round"]]
        return row

    def test_four_unresolved_topics_remain_open_after_standard_receipts(self):
        # Four fresh projects with first payments published on different floors.
        # The public approval belongs to the previous review week.
        topics = {"721": 5, "722": 13, "723": 5, "724": 9}
        for topic, floor in topics.items():
            self.grant(topic, floor=floor-2)
            self.sync(topic)
            with self.store.transaction() as db:
                # A new applicant reply opened the execution round before the transfer.
                card = dict(title="Project " + topic, bucket="in_progress", latest_op_floor=floor-1)
                agenda_rounds.sync(db, WEEK, {topic: card}, [], utcnow())
                execution_signals._save(db, "execution_history:" + topic, dict(
                    week=WEEK, observed=WEEK, events=[], tracking={}, incomplete=False))
            self.publish(self.notice(topic), floor)
        with self.store.read_snapshot() as db:
            db.execute("PRAGMA query_only=ON")
            records = mcp_weekly.snapshot(db)["records"]
            board = mcp_tools.board(db)
            for topic, floor in topics.items():
                with self.subTest(topic=topic):
                    card = mcp_tools.context(db, topic, WEEK, board)
                    self.assertTrue(card["votable"])
                    self.assertTrue(card["on_agenda"] and card["review_optional"])
                    self.assertFalse(card["closed"])
                    panel = panel_details.detail(db, topic=topic, member=api.A, week=WEEK, cached={},
                                                 board={}, weekly=[], pre_reviews=[], records=records, meetings=[])
                    self.assertFalse(panel["closed"])
                    self.assertEqual(execution_funds.snapshot(db, topic, meetings=[])["paid_ckb"], "40000")
                    item, = mcp_weekly.decisions(db, topic, WEEK)
                    self.assertFalse(item["decision"] or item["selectable"])
                    self.assertEqual(item["status"], "无需回复")
                    row, record = mcp_weekly.lookup(db, item["row_id"], WEEK)
                    self.assertEqual(item["first_notices"], row["first_notices"])
                    self.assertEqual(record["drafts"][0]["floor"], floor)
                    notice, = row["first_notices"]
                    self.assertEqual((notice["floor"], notice["percent"], notice["amount"], notice["currency"]),
                                     (floor, "20", "40000", "CKB"))
                    self.assertNotIn(WALLET, str(item))
                    self.assertNotIn("0x" + topic.zfill(64), str(item))
            self.assertEqual(mcp_weekly.check(db, WEEK)["counts"]["published"], 0)
        room = live_meeting.action(self.store, api.HOST, WEEK, dict(action="start", topics=list(topics)))
        self.assertEqual([item["topic_id"] for item in room["queue"]], list(topics))
        self.assertFalse(room["skipped"])

    def test_edited_receipt_does_not_change_financial_evidence_or_close_review(self):
        topic = "731"
        self.grant(topic)
        self.sync(topic)
        draft = self.notice(topic)
        self.publish(draft, 9)
        # Simulate a pre-upgrade published record. New writes reject stale receipts.
        basis = self.store.review_document(draft)["basis"]
        other = "0x" + "a" * 64
        basis["draft_context"]["materials"]["payment"].update(amount="76923", tx_hash=other)
        with self.store.transaction() as db:
            db.execute("UPDATE review_drafts SET basis_json=? WHERE id=?", (json.dumps(basis), draft))
        original = self.store.review_document(draft)
        with self.store.read_snapshot() as db:
            info = execution_funds.snapshot(db, topic, meetings=[])
            self.assertEqual(info["paid_ckb"], "")
            self.assertIn("第 9 楼打款通知与金额或交易记录不一致", info["warning"])
            self.assertTrue(mcp_tools.context(db, topic, WEEK, mcp_tools.board(db))["votable"])
            item, = mcp_weekly.decisions(db, topic, WEEK)
            notice, = item["first_notices"]
            self.assertEqual(notice["floor"], 9)
            self.assertTrue(notice["conflict"])
            self.assertNotIn("amount", notice)
        for tx in ("0x" + topic.zfill(64), other):
            payload = self.notice_payload(topic)
            payload["supplement"] = payload["supplement"].replace("0x" + topic.zfill(64), tx)
            self.assertEqual(self.f.call(api.DRAFT, payload)[0], 409)
        self.assertEqual(self.store.review_document(draft), original)

    def test_same_week_approval_first_payment_and_formal_response(self):
        topic = "725"
        self.sync(topic, "pending")
        approval = self.grant(topic, WEEK)
        self.assertTrue(self.store.agenda_context(topic, WEEK)["closed"])
        self.sync(topic, waiting=True)
        info = self.store.agenda_context(topic, WEEK)
        self.assertIn(7000+approval, info["handled_posts"])
        self.assertFalse(info["closed"])
        notice = self.notice(topic)
        self.publish(notice, 5)
        original = self.store.review_document(notice)
        self.assertFalse(self.store.agenda_context(topic, WEEK)["closed"])
        self.f.vote(topic, "通过", note="本轮请确认交付。")
        row = self.current(topic)
        self.assertTrue(row["confirmable"], row)
        code, data = self.f.call(api.CONFIRM, dict(self.f.ref(row), week=WEEK, decision="通过评审",
                                                 note="本轮演示符合要求。"))
        self.assertEqual(code, 200, data)
        selected = self.current(topic)
        self.assertTrue(selected["selectable"], selected)
        payload = self.f.plan(selected)
        code, reply = self.f.call(api.DRAFT, payload)
        self.assertEqual(code, 200, reply)
        self.assertEqual(self.current(topic)["status"], "已起草")
        self.assertEqual(self.f.call(api.DRAFT, payload)[0], 409)
        self.publish(reply["draft_id"], 7)
        self.assertEqual(self.current(topic)["status"], "已发布")
        self.assertTrue(self.store.agenda_context(topic, WEEK)["closed"])
        with self.assertRaises(ReviewConflict):
            self.f.vote(topic, "拒绝")
        self.assertEqual(self.store.review_document(notice), original)
        self.assertEqual(len(self.store.review_drafts()), 3)

    def test_unpublished_notice_and_manual_decision_can_coexist(self):
        topic = "726"
        self.sync(topic)
        notice = self.notice(topic, first_payment.NAME)
        row = self.current(topic)
        self.assertNotIn(row["status"], ("已起草", "已发布"))
        self.assertFalse(row["first_notices"][0]["floor"])
        code, value = self.f.call("/api/weekly-minutes/edit", dict(
            self.f.ref(row), week=WEEK, decision="未通过评审", note="还需补交验收材料。"))
        self.assertEqual(code, 200, value)
        manual = self.current(topic)
        self.assertTrue(manual["selectable"], manual)
        code, value = self.f.call(api.DRAFT, self.f.plan(manual))
        self.assertEqual(code, 200, value)
        self.assertNotEqual(value["draft_id"], notice)
        self.publish(notice, 5)
        self.assertFalse(self.store.agenda_context(topic, WEEK)["closed"])
        final = self.current(topic)
        self.assertEqual((final["decision"], final["status"]), ("未通过评审", "已起草"))
        self.assertEqual(final["first_notices"][0]["floor"], 5)

    def test_receipt_retry_never_duplicates_or_replaces_a_reviewed_publication(self):
        topic = "727"
        self.sync(topic)
        draft = self.notice(topic)
        pristine = self.store.review_document(draft)
        self.assertEqual(self.notice(topic), draft)
        self.assertEqual(self.store.review_document(draft), pristine)
        payload = self.notice_payload(topic)
        # Reusing this receipt in a new week must not create a new notification.
        with patch.object(server, "_meeting_week", return_value="2026-12-16"):
            self.assertEqual(self.f.call(api.DRAFT, payload)[0], 409)
        self.store.mark_review_draft(draft, api.A)
        reviewed = self.store.review_document(draft)
        self.assertEqual(self.f.call(api.DRAFT, payload)[0], 409)
        self.assertEqual(self.store.review_document(draft), reviewed)
        self.publish(draft, 5)
        published = self.store.review_document(draft)
        for week in (WEEK, "2026-12-16"):
            with self.subTest(week=week), patch.object(server, "_meeting_week", return_value=week):
                code, response = self.f.call(api.DRAFT, payload)
                self.assertEqual(code, 409, response)
                self.assertIn("首款", response["error"])
        self.assertEqual(self.store.review_document(draft), published)
        self.assertEqual(len(self.store.review_drafts()), 1)

    def test_auto_payment_does_not_consume_existing_progress_votes(self):
        topic = "729"
        self.sync(topic)
        self.store.save_meeting_opinion(topic, WEEK, api.A, "提醒更新", "请更新进展", review_scene="progress")
        notice = self.notice(topic, role_reply_templates.AUTO_TEMPLATE)
        self.publish(notice, 5)
        self.assertFalse(self.store.agenda_context(topic, WEEK)["closed"])
        self.assertFalse(self.store.review_document(notice)["basis"].get("committee_opinions"))

    def test_existing_progress_votes_do_not_define_or_stale_the_payment_notice(self):
        topic = "728"
        self.sync(topic)
        self.store.save_meeting_opinion(topic, WEEK, api.A, "提醒更新", "请周五前更新进展", review_scene="progress")
        before = self.store.meeting_opinions(topic, WEEK)
        draft = self.notice(topic)
        self.publish(draft, 5)
        self.assertEqual(self.store.meeting_opinions(topic, WEEK), before)
        doc = self.store.review_document(draft)
        self.assertFalse(doc["basis"].get("committee_opinions"))
        self.assertNotIn("请周五前更新进展", doc["draft_content"])
        self.store.save_meeting_opinion(topic, WEEK, api.B, "提醒更新", "请周五前更新进展", review_scene="progress")
        row = self.current(topic)
        self.assertEqual((row["decision"], row["status"]), ("提醒更新", "可起草"))
        with self.store.read_snapshot() as db:
            item, = mcp_weekly.decisions(db, topic, WEEK)
            _, record = mcp_weekly.lookup(db, item["row_id"], WEEK)
            self.assertEqual(record["drafts"][0]["reasons"], [])
            self.assertNotIn("publication_warning", record)
        code, value = self.f.call(api.DRAFT, self.f.plan(row))
        self.assertEqual(code, 200, value)
        self.assertNotEqual(value["draft_id"], draft)
        self.assertEqual(self.store.review_document(draft), doc)
