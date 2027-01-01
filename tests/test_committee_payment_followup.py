"""Linked publications and material weeks through offline loopback endpoints."""
import unittest
from unittest.mock import patch

import test_committee_tasks as tasks
import test_review_calendar as calendar
import test_review_requests as requests
from spark_web import review_calendar, server


HOME = "/api/committee-tasks?contract=v1"
DETAIL = "/api/committee-tasks/detail?contract=v1&topic_id="


class PaymentFollowup(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(server, "utcnow", return_value="2026-12-18T03:00:00+00:00"))
        panel = self.panel = tasks.TaskPanel()
        self.addCleanup(panel.doCleanups)
        panel.setUp()
        panel.f.app.data["meetings"] = []
        self.store = panel.store
        self.enterContext(patch.object(server, "_current_forum_weekly", return_value=None))
        self.enterContext(patch.object(server, "_pre_review_decisions", return_value=[]))
        self.enterContext(patch.object(server.mcp_access, "enabled", return_value=False))

    def prepare(self, *, separate=False, decision="通过评审", funding_action="", request=None, publish=True):
        """Record a local #8 association, then sync a courtesy at #9. No Talk calls."""
        title = "示例项目 · 阶段交付"
        opening = "示例提案，分阶段交付。"
        if request is None:
            request = "请验收 M1。" if separate else "请验收 M1 并拨付第二笔资金。"
        posts = [requests.post(1, opening)]
        if separate:
            posts.extend([requests.post(5, "请发放第二笔款。"), requests.post(6, "请对项目进行最终验收。")])
        posts.append(requests.post(7, request))

        def sync(floor, text):
            card = dict(post_id="900", title=title, latest_op_floor=floor, latest_op_content=text,
                        body_hash="body", latest_hash=str(floor))
            cache = self.panel.f.cached
            cache.update(items={"in_progress": [card]}, applicant_updates={"900": dict(card, bucket="in_progress")})
            source = dict(requests.observe(*posts), observed="2026-12-18")
            server.legacy.applicant_snapshot.return_value = {"900": [
                dict(floor=1, text=opening), dict(floor=7, text=request), dict(floor=floor, text=text)]}
            with patch.object(server.legacy, "execution_snapshot", return_value={"900": (card, source)}):
                server._sync_agenda(cache)

        sync(7, request)
        if not publish:
            return
        resolution = dict(request_floor="7", decision=decision, review_scene="milestone",
                          funding_action=funding_action)
        draft = self.store.save_review_draft("900", title, "", "reply", "PRIVATE_BODY",
                                             basis={"resolution": resolution}, reply_week=self.panel.week)
        reviewed = self.store.mark_review_draft(draft, "operator")
        self.store.set_draft_publication(draft, reviewed["revision"], "operator", dict(
            id=10008, post_number=8, url="https://talk.nervos.org/t/900/8", created_at="2026-12-17T00:08:00Z"))
        posts.extend([requests.post(8, "委员会回复。", committee=True, reply=7), requests.post(9, "谢谢！")])
        sync(9, "谢谢！")

    def read(self, path, token="host"):
        code, result = self.panel.get(path, token=token)
        self.assertEqual(code, 200, result)
        self.assertNotIn("PRIVATE_", str(result))
        return result

    def snapshot(self):
        return [self.store.query("SELECT * FROM " + table) for table in (
            "agenda_rounds", "meeting_opinions", "review_drafts", "review_draft_reviews", "meta", "audit_events")]

    def assert_open_payment(self, detail, phrase, matters):
        execution = detail["execution"]
        self.assertTrue(execution["needs_reply"] and execution["payment_requested"])
        self.assertEqual(execution["request_floor"], 7)
        item, = execution["review_items"]
        self.assertEqual((item["floor"], item["matters"]), (7, matters))
        payment, = [row for row in detail["focus"]["funds"] if row["label"] == "本次申请"]
        self.assertEqual(payment["floor"], 7)
        for text in (execution["primary_summary"], item["summary"], payment["value"]):
            self.assertIn(phrase, text)
        # A requested amount is not an approval or a payment.
        for key in ("approved_ckb", "paid_ckb"):
            self.assertIsNone(detail["funds"][key])

    def test_combined_request_before_review_preserves_both_matters_and_full_amount(self):
        self.prepare(request="请验收本阶段，并按原约定拨付 30,000 CKB", publish=False)
        before = self.snapshot()
        detail = self.read(DETAIL + "900")
        self.assert_open_payment(detail, "按原约定拨付 30,000 CKB", {"review": "open", "payment": "open"})
        self.assertIn("请验收本阶段", detail["execution"]["primary_summary"])
        self.assertEqual(self.snapshot(), before)

    def test_combined_request_after_review_retains_only_original_floor_payment(self):
        self.prepare(request="请验收本阶段，并按原约定拨付 30,000 CKB")
        before = self.snapshot()
        detail = self.read(DETAIL + "900")
        self.assert_open_payment(detail, "按原约定拨付 30,000 CKB", {"review": "handled", "payment": "open"})
        self.assertEqual((detail["floor"], detail["execution"]["review_items"][0]["review_reply_floor"]), (9, 8))
        tasks = self.read(HOME)["tasks"]
        row, = tasks["followup"]
        self.assertEqual((row["followup_kind"], row["focus"]["floor"]), ("payment", 7))
        matter, = row["focus"]["matters"]
        self.assertEqual((matter["kind"], matter["status"], matter["review_reply_floor"]), ("payment", "open", 8))
        for excerpt in (row["focus"]["excerpt"], matter["excerpt"]):
            self.assertIn("按原约定拨付 30,000 CKB", excerpt)
        self.assertFalse(tasks["vote"] or tasks["waiting"])
        self.assertEqual(self.snapshot(), before)

    def test_single_payment_detail_keeps_thousands_separator_and_currency(self):
        request = "申请发放 20,000 CKB"
        self.prepare(request=request, publish=False)
        before = self.snapshot()
        self.assert_open_payment(self.read(DETAIL + "900"), request, {"payment": "open"})
        self.assertEqual(self.snapshot(), before)

    def test_only_liaison_sees_open_payment_after_linking_review_and_courtesy(self):
        self.prepare()
        before = self.snapshot()
        detail = self.read(DETAIL + "900")
        self.assertFalse(detail["archived"])
        self.assertTrue(detail["closed"])
        self.assertEqual((detail["round_number"], detail["floor"]), (1, 9))
        item, = detail["execution"]["review_items"]
        self.assertEqual((item["floor"], item["review_reply_floor"]), (7, 8))
        self.assertEqual(item["matters"], {"payment": "open", "review": "handled"})
        home = self.read(HOME)["tasks"]
        row, = home["followup"]
        self.assertEqual(row["followup_kind"], "payment")
        self.assertEqual(row["target"], dict(type="project", topic_id="900", week=detail["week"], round_number=1))
        self.assertFalse(row["missing"])
        self.assertFalse(home["vote"] or home["waiting"])
        self.assertEqual((row["focus"]["floor"], row["focus"]["excerpt"]), (7, item["summary"]))
        matter, = row["focus"]["matters"]
        self.assertEqual((matter["kind"], matter["status"], matter["review_reply_floor"]), ("payment", "open", 8))
        self.assertFalse(any(self.read(tasks.URL)["tasks"].values()))
        for token in ("editor", "team3", self.panel.f.app.token):
            self.assertFalse(any(self.read(HOME, token)["tasks"].values()))
        self.assertEqual(self.snapshot(), before)

    def test_payment_on_another_floor_survives_even_if_primary_is_not_payment(self):
        self.prepare(separate=True)
        detail = self.read(DETAIL + "900")
        self.assertFalse(detail["execution"]["payment_requested"])
        self.assertEqual(detail["execution"]["request_floor"], 6)
        row, = self.read(HOME)["tasks"]["followup"]
        self.assertEqual(row["focus"]["floor"], 5)
        self.assertIn("第二笔", row["focus"]["excerpt"])
        self.assertEqual({(m["kind"], m["floor"]) for m in row["focus"]["matters"]},
                         {("review", 6), ("payment", 5)})

    def test_explicit_payment_decision_does_not_trigger_another_request(self):
        self.prepare(funding_action="approve")
        item, = self.read(DETAIL + "900")["execution"]["review_items"]
        self.assertEqual(item["matters"]["payment"], "handled")
        self.assertFalse(any(self.read(HOME)["tasks"].values()))


class CachedContinuation(unittest.TestCase):
    def test_unsynced_week_uses_original_post_and_warns_in_both_endpoints(self):
        f = calendar.Calendar()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.change("reschedule", planned="2026-12-23T17:00")
        with f.app.store.transaction() as conn:
            review_calendar.put(conn, "panel_posts:11041", dict(
                at=calendar.TUE, floor=23, body_hash="a", latest_hash="same", body="初始提案", update="原期材料"))
        f.when = calendar.WED
        f.snapshot.clear()
        server._sync_agenda({})
        self.enterContext(patch.object(server.legacy, "applicant_snapshot", return_value={
            "11041": [dict(floor=23, text="未同步修订")]}))
        detail = f.call(DETAIL + "11041")
        home = f.call(HOME)["tasks"]
        row, = [r for rows in home.values() for r in rows if r["topic_id"] == "11041"]
        for value in (detail, row):
            self.assertEqual((value["week"], value["material_week"]), (calendar.A, calendar.B))
            self.assertTrue(value["focus"]["stale"])
            self.assertNotIn("未同步修订", str(value))
        self.assertEqual((detail["floor"], detail["update"]), (23, "原期材料"))
        self.assertEqual((row["focus"]["floor"], row["focus"]["excerpt"]), (23, "原期材料"))
