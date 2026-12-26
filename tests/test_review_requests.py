"""Replays of execution reviews. No network, forum writes or production database."""
from copy import deepcopy
from datetime import date
from html import escape
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import execution_context, execution_signals as signals, mcp_tools, review_requests
from spark_web.storage import Store
from spark_web.timeline_funding_history import HISTORY


def post(floor, text, *, committee=False, reply=None):
    return dict(post_number=floor, username="xingtianchunyan" if committee else "builder",
                created_at=f"2026-12-17T00:{floor:02d}:00Z", cooked=escape(text), reply_to_post_number=reply)


def observe(*posts):
    return signals.observe(list(reversed(posts)), "builder", {})


def replay(source, **kw):
    return signals.evaluate(source, signals.defaults(), now=date(2026, 12, 22), **kw)


def index(result):
    return {int(row["floor"]): row for row in result["review_items"]}


class Classification(unittest.TestCase):
    def test_requests_for_an_installment_or_changes_are_actionable(self):
        for text in ("申请第二笔请款。", "申请二期请款 20%。", "请发放中期款。"):
            with self.subTest(text=text):
                row = replay(observe(post(2, text)))
                self.assertTrue(row["needs_reply"] and row["payment_requested"])
                self.assertEqual(row["scene"], "milestone")
        for text in ("申请延期两周。", "申请调整交付范围。", "申请范围调整。",
                     "I would like to request a two-week extension.", "Extension request",
                     "We request a change to the scope."):
            with self.subTest(text=text):
                row = replay(observe(post(2, text)))
                self.assertTrue(row["needs_reply"])
                self.assertFalse(row["payment_requested"])
                self.assertEqual(row["scene"], "progress")
                self.assertIn("变更", row["reason"])
                self.assertEqual(index(row)[2]["matters"], {"change": "open"})
        for text in ("本周不请款。", "无需申请延期。", "下周再申请调整范围。", "我计划申请延期两周。",
                     "上次请款已处理。", "We will request an extension later.", "Implemented a browser extension."):
            with self.subTest(text=text):
                self.assertFalse(replay(observe(post(2, text)))["requests"])

    def test_only_unqualified_courtesies_are_excluded(self):
        for text in ("收到，谢谢！", "非常感谢！", "感谢各位委员的支持！", "Thanks, everyone!",
                     "Thanks for the clarification!", "Thank you for your feedback!"):
            self.assertTrue(signals.is_courtesy(text), text)
            self.assertTrue(observe(post(2, text))["events"][0]["courtesy"])
        for text in ("谢谢，申请延期两周。", "谢谢，已补件。", "Thank you! M1 delivered.",
                     "谢谢！ https://example.org/demo", "Thanks?"):
            self.assertFalse(signals.is_courtesy(text), text)
        for rich in ('<pre>print(1)</pre>', '<img src="image">', '<a href="https://example.org">demo</a>'):
            p = dict(post(2, "Thanks"), cooked="Thanks!" + rich)
            self.assertFalse(signals.is_courtesy("Thanks!", p))
            self.assertFalse(observe(p)["events"][0]["courtesy"])

    def test_future_offers_and_url_parameters(self):
        for text in ("Then we check whether the three rules are present in the file:",
                     "and explain how the feedback informs the final milestone.",
                     "Per-event sign-up links (?cohort=<event>) so every action is attributed to its event.",
                     "See /demo?cohort=week-4&theme=dark", "https://example.org/?cohort=1",
                     "I can share the draft for review before the next event.",
                     "I'll share the survey for review later.",
                     "I will be submitting a new report for review next week.",
                     "We will submit the report for review next week.",
                     "我可以在下次活动前提交问卷草稿供评审。", "下次活动后再提交验收。"):
            with self.subTest(text=text):
                self.assertEqual(signals._intent(text)[0], [])
        self.assertEqual(signals._intent("Does (?cohort=1) work?")[0], ["question"])
        self.assertIn("review", signals._intent("I can share the draft for review. Please review M2 now.")[0])
        self.assertIn("review", signals._intent("M2 is ready for review.")[0])
        self.assertIn("review", signals._intent("Please review M2 and provide feedback on the demo.")[0])
        self.assertIn("review", signals._intent("Any updates on this event? Please review M2.")[0])
        self.assertNotIn("review", signals._intent("I would like feedback on the review process.")[0])
        self.assertIn("payment", signals._intent("请问能否发放尾款？")[0])
        self.assertIn("payment", signals._intent(
            "I would like to request the second installment and can share the draft for review if needed.")[0])

    def test_explanation_with_a_work_example_does_not_reset_weekly_clock(self):
        event, = observe(post(44, "Remedial measures. Users completed a build. I can share the draft for review."))["events"]
        self.assertEqual(event["report_kind"], "supplement")
        self.assertFalse(event["progress"])
        report, = observe(post(45, "Week 4 Progress Report. Remedial measures. Users completed a build."))["events"]
        self.assertTrue(report["progress"])

    def test_questions_even_without_a_question_mark_and_actual_installments(self):
        for text in ("Any response for the next allocation", "I would appreciate an update on the funds allocation",
                     "Please confirm when the second payment is due.", "请问第二笔拨款什么时候发放？"):
            with self.subTest(text=text):
                self.assertEqual(signals._intent(text)[0], ["question"])
        for text in ("Second installment request", "Please release the second instalment", "申请发放第二笔款"):
            self.assertEqual(signals._intent(text)[0], ["payment"])
            self.assertEqual(review_requests.requested_part(text), "second")
        for text in ("第二次活动申请拨款", "Request for next payment after the second installment and third payment"):
            self.assertFalse(review_requests.requested_part(text))

    def test_known_old_false_positives_are_rechecked_without_mutating_cache(self):
        source = dict(events=[
            dict(floor=28, applicant=True, flags=["payment"], summary="Request for early finance installment"),
            dict(floor=41, applicant=True, flags=["question"], summary="Sign-up links (?cohort=<event>)."),
            dict(floor=44, applicant=True, flags=["review","question"],
                 summary="Sign-up link (?cohort=<event>). · I can share the draft for review before the next event."),
            dict(floor=45, applicant=True, flags=["question"], summary="Any update???")])
        before = deepcopy(source)
        result = replay(source)
        self.assertEqual(result["request_floor"], "28")
        self.assertEqual([r["floor"] for r in result["requests"]], ["45", "28"])
        self.assertEqual(index(result)[44]["status"], "reference")
        self.assertEqual(source, before)

    def test_primary_stays_addressable_beyond_ten_newer_questions(self):
        result = replay(observe(post(2, "Please conduct the final review."),
                                *(post(n, "Any news from the committee?") for n in range(3, 19))))
        self.assertEqual(result["request_floor"], "2")
        self.assertEqual([int(i["floor"]) for i in result["review_items"]], list(range(18, 1, -1)))
        self.assertIn("final review", execution_context.primary_request(result)["request_summary"])
        self.assertNotIn("Any news", execution_context.primary_request(result)["request_summary"])


class Resolution(unittest.TestCase):
    def test_review_and_payout_on_one_floor_can_be_answered_in_either_order(self):
        source = observe(post(2, "请验收 M1 并拨付第二笔资金。"))
        original = deepcopy(source)
        initial = replay(source)
        self.assertEqual(index(initial)[2]["matters"], {"review": "open", "payment": "open"})
        self.assertIn("验收与请款", initial["reason"])
        for first, remaining, last in (("通过评审", "payment", "同意拨款"), ("同意拨款", "review", "通过评审")):
            with self.subTest(first=first):
                replies = [dict(floor=3, request_floor="2", decision=first)]
                row = replay(source, publications=replies)
                self.assertTrue(row["needs_reply"])
                self.assertEqual(row["payment_requested"], remaining == "payment")
                self.assertEqual((row["request_floor"], row["request_hash"]), ("2", initial["request_hash"]))
                item = index(row)[2]
                self.assertEqual((item["status"], item["kind"]), ("open", remaining))
                self.assertEqual(item["matters"][remaining], "open")
                self.assertIn("请款仍待处理" if remaining == "payment" else "验收仍待处理", item["resolution"])
                self.assertNotIn("payment_floor", item)
                duplicate = dict(replies[0], floor=4)
                self.assertTrue(replay(source, publications=replies + [duplicate])["needs_reply"])
                row = replay(source, publications=replies + [dict(floor=5, request_floor="2", decision=last)])
                self.assertFalse(row["needs_reply"])
                item = index(row)[2]
                self.assertEqual(item["matters"], {"review": "handled", "payment": "handled"})
                self.assertEqual({item["review_reply_floor"], item["funding_reply_floor"]}, {"3", "5"})
                self.assertNotIn("payment_floor", item)
        self.assertEqual(source, original)

    def test_only_explicit_combination_closes_both_and_an_unrelated_choice_closes_neither(self):
        source = observe(post(2, "请验收 M1 并拨付第二笔资金。"))
        for decision, action, pending in (("通过评审 + 同意拨款", "", False), ("通过评审", "approve", False),
                                          ("通过评审", "none", True), ("通过评审", "", True)):
            pub = dict(floor=3, request_floor="2", decision=decision, budget="20%", funding_action=action)
            result = replay(source, publications=[pub])
            self.assertEqual(result["needs_reply"], pending)
            self.assertNotIn("payment_floor", index(result)[2])
        for text, other in (("请验收 M2。", "同意拨款"), ("第二笔请款。", "通过评审")):
            pub = dict(floor=3, request_floor="2", decision=other)
            self.assertTrue(replay(observe(post(2, text)), publications=[pub])["needs_reply"])

    def test_explicit_supplement_reopens_only_matching_request(self):
        posts = [post(2, "请验收 M1 并拨付第二笔资金。"), post(3, "请补件。", committee=True, reply=2)]
        for text in ("已补件，请查收。", "按要求已补交附件。", "已按要求补充，请查收。", "已上传附件，请查收。",
                     "I have uploaded the requested files."):
            with self.subTest(text=text):
                row = replay(observe(*posts, post(4, text, reply=3)))
                self.assertEqual(row["request_floor"], "4")
                self.assertEqual(index(row)[4]["origin_floor"], "2")
                self.assertTrue(row["needs_reply"] and row["payment_requested"])
                self.assertEqual(index(row)[4]["matters"], {"review": "open", "payment": "open"})
        for text in ("收到，谢谢！", "下周再补件。", "请问需要补充哪些材料？", "我计划提交补充材料。"):
            row = replay(observe(*posts, post(4, text, reply=3)))
            self.assertEqual(index(row)[2]["status"], "waiting")

    def test_approval_without_target_and_a_different_milestone_cannot_close_one_request(self):
        result = replay(observe(post(2, "Please review M2."), post(3, "M1已通过验收。", committee=True)))
        self.assertEqual(index(result)[2]["status"], "open")
        targeted = replay(observe(post(2, "Please review M2."), post(3, "M2已通过验收。", committee=True, reply=2)))
        self.assertEqual(index(targeted)[2]["status"], "handled")

    def test_promise_and_clarification_are_not_submitted_materials(self):
        for text in ("I will share additional evidence next week.", "No additional evidence yet.",
                     "Can you let me know what additional evidence you need?", "下周再提交补充材料。"):
            with self.subTest(text=text):
                result = replay(observe(post(2, "Please review M2."),
                                        post(3, "Please provide additional evidence.", committee=True, reply=2),
                                        post(4, text, reply=3)))
                self.assertEqual(index(result)[2]["status"], "waiting")

    def test_receipt_ack_and_response_to_main_post_do_not_close_applicant_request(self):
        result = replay(observe(post(2, "When do I receive the second installment?"),
                                post(3, "We confirm that we received your message and will respond soon.",
                                     committee=True, reply=2),
                                post(4, "The calculation is as follows. We use a fixed rate.", committee=True, reply=1)))
        self.assertEqual(index(result)[2]["status"], "open")

    def test_old_publication_without_hash_precedes_applicant_edit(self):
        result = replay(observe(post(2, "Please review M2.")), publications=[
            dict(floor=3, request_floor="2", decision="通过评审", published_at="2026-12-16T20:00:00Z")])
        self.assertEqual(index(result)[2]["status"], "open")

    def test_targeted_answers_do_not_dismiss_other_requests(self):
        source = observe(post(2, "Please review M2."), post(3, "How was this amount calculated?"),
                         post(4, "Any update from the committee?"),
                         post(5, "The calculation is as follows. We used the original rate.", committee=True, reply=3),
                         post(6, "Thanks!", committee=True, reply=4))
        result = replay(source)
        self.assertEqual(result["request_floor"], "2")
        self.assertEqual(index(result)[3]["reply_floor"], "5")
        self.assertEqual(index(result)[3]["status"], "handled")
        self.assertEqual([r["floor"] for r in result["requests"]], ["4","2"])
        self.assertNotIn("calculated", result["request_summary"])

    def test_acknowledgement_is_not_completion_or_a_reason_to_hide_a_new_question(self):
        result = replay(observe(post(2, "Please review M2"), post(5, "Any update???")),
                        publications=[dict(floor=3, decision="待定论", request_floor="2")])
        self.assertEqual(index(result)[2]["status"], "acknowledged")
        self.assertEqual(index(result)[2]["reply_floor"], "3")
        self.assertEqual(result["request_floor"], "5")
        self.assertTrue(result["needs_reply"])

    def test_supplement_is_bound_to_correct_followup(self):
        posts = [post(2, "Please review M1."), post(3, "Please review M2."),
                 post(4, "Please provide the M1 demo.", committee=True, reply=2),
                 post(5, "Please provide the M2 recording.", committee=True, reply=3),
                 post(6, "Week 2 update. Released a demo."), post(7, "Any update on my report?")]
        pending = replay(observe(*posts))
        self.assertEqual([index(pending)[n]["status"] for n in (2,3,6,7)], ["waiting","waiting","reference","open"])
        result = replay(observe(*posts, post(8, "Demo video as requested", reply=4)))
        self.assertEqual(result["request_floor"], "8")
        self.assertEqual(index(result)[8]["kind"], "supplement")
        self.assertEqual(index(result)[8]["origin_floor"], "2")
        self.assertEqual(index(result)[8]["reply_floor"], "4")
        self.assertEqual(index(result)[3]["status"], "waiting")
        self.assertEqual(index(result)[2]["status"], "handled")

    def test_superseded_digest_cannot_close_edited_post(self):
        pub = dict(floor=4, decision="通过评审", request_floor="2", request_hash="old")
        result = replay(observe(post(2, "Please review M1 amended.")), publications=[pub])
        self.assertEqual(index(result)[2]["status"], "open")
        self.assertIn("修订", result["warning"])

    def test_mcp_projection_does_not_leak_private_fields(self):
        info = dict(review_items=[dict(floor="4", status="open", summary="contact secret@example.org",
                                       internal_note="PRIVATE", digest="PRIVATE", address="PRIVATE")])
        self.assertNotIn("review_items", mcp_tools.execution_view(info))
        public = mcp_tools.execution_view(info, full=True)
        self.assertEqual(public["review_items"][0]["floor"], "4")
        self.assertNotIn("PRIVATE", str(public))
        self.assertNotIn("secret@example.org", str(public))


class Receipt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "test.db")
        self.source = observe(
            post(17, "Week 2 Progress Report: released the new build."), post(18, "Second installment request"),
            post(19, "Second payment", committee=True), post(21, "What is the approved amount?"),
            post(22, "Supplement", committee=True), post(23, "Could you explain how they were calculated?"),
            post(28, "Just a polite reminder that I am request for early finance installment."),
            post(36, "Does this cover what the committee needs for the report?"),
            post(39, "I would also appreciate an update on the funds allocation."),
            post(41, "Point by point: report and raw data. Per-event sign-up links (?cohort=<event>)."),
            post(42, "Any response for the next allocation"),
            post(44, "Remedial measures. Link (?cohort=<event>). I can share the draft for review before the next event."),
            post(45, "Any update from the spark committee???"))
        self.source.update(week="2026-12-16", observed="2026-12-22")
        for event in self.source["events"]:
            if not event["applicant"]:
                event["notice_digest"] = HISTORY["10807"][str(event["floor"])]["digest"]

    def current(self):
        with self.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            return signals._current(conn, "10807", self.source["week"], self.source, [])

    def test_corven_replay(self):
        result = self.current()
        self.assertEqual(result, self.current())
        self.assertEqual((result["request_floor"], result["scene"]), ("28","milestone"))
        self.assertTrue(result["payment_requested"])
        self.assertEqual([r["floor"] for r in result["requests"]], ["45","42","39","36","28","23","21"])
        self.assertTrue(result["request_summary"].startswith("#45 "))
        self.assertEqual(result["primary_summary"], index(result)[28]["summary"])
        rows = index(result)
        self.assertEqual(rows[18]["status"], "handled")
        self.assertEqual(rows[18]["payment_floor"], "19")
        self.assertEqual(rows[21]["status"], "open")
        self.assertEqual(rows[17]["kind"], "progress")
        for floor in (41,44):
            self.assertEqual(rows[floor]["kind"], "supplement")
            self.assertEqual(rows[floor]["status"], "reference")

    def test_conflicts_missing_receipts_and_incomplete_sources_stay_open(self):
        for change in (dict(incomplete=True), dict(events=[e for e in self.source["events"] if e["floor"] != 19])):
            with patch.dict(self.source, change):
                self.assertEqual(index(self.current())[18]["status"], "open")
        with patch.object(review_requests.payment_guard, "foreign_owner", return_value=True):
            self.assertEqual(index(self.current())[18]["status"], "open")
        with patch.dict(self.source["events"][2], notice_digest="changed"):
            self.assertEqual(index(self.current())[18]["status"], "open")
        with patch.dict(self.source["events"][1], updated="2026-12-21T00:00:00Z"):
            self.assertEqual(index(self.current())[18]["status"], "open")

    def test_receipts_do_not_answer_review_or_ambiguous_claims(self):
        notice = post(4, "Payment", committee=True)
        duplicate = replay(observe(post(2, "Second installment request"), post(3, "Second installment request"),
                                   notice), receipts={4:"second"})
        self.assertEqual(len(duplicate["requests"]), 2)
        mixed = replay(observe(post(2, "Please review M2 and release the second installment."), notice),
                       receipts={4:"second"})
        self.assertEqual(index(mixed)[2]["payment_floor"], "4")
        self.assertEqual(index(mixed)[2]["status"], "open")
        self.assertTrue(mixed["needs_reply"])
        self.assertFalse(mixed["payment_requested"])
        self.assertEqual(index(mixed)[2]["kind"], "review")
        self.assertEqual(index(mixed)[2]["matters"], {"review": "open", "payment": "handled"})
        completed = replay(observe(post(2, "请验收 M2 并处理第二笔请款。"), notice),
                           publications=[dict(floor=3, request_floor="2", decision="通过评审")],
                           receipts={4:"second"})
        self.assertFalse(completed["needs_reply"])
        self.assertEqual(index(completed)[2]["payment_floor"], "4")
        self.assertEqual(index(completed)[2]["review_reply_floor"], "3")
        later = replay(observe(post(2, "I received my second installment. I request the next installment."),
                               notice), receipts={4:"second"})
        self.assertEqual(index(later)[2]["status"], "open")
        self.assertNotIn("payment_floor", index(later)[2])
        amounts = replay(observe(post(2, "Second installment request for 99,000 CKB."), notice),
                         receipts={4:"second"})
        self.assertEqual(index(amounts)[2]["status"], "open")

    def test_committee_approval_and_actual_payment_are_independent_links(self):
        source = observe(post(2, "Second installment request"), post(5, "Payment", committee=True))
        pub = dict(floor=4, decision="同意拨款", request_floor="2")
        approved = replay(source, publications=[pub])
        self.assertNotIn("payment_floor", index(approved)[2])
        paid = replay(source, publications=[pub], receipts={5:"second"})
        self.assertEqual(index(paid)[2]["reply_floor"], "4")
        self.assertEqual(index(paid)[2]["payment_floor"], "5")
