"""Synthetic public threads and in-memory SQLite only. No live services."""
from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

from spark_web import agenda_rounds, committee_contract, committee_task_evidence as evidence, legacy, pending_timeout
import test_review_requests as requests


WEEK = "2026-12-23"
PREVIOUS = "2026-12-16"


class TaskEvidence(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(agenda_rounds.SCHEMA + "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);")
        self.snapshot = self.enterContext(patch.object(legacy, "applicant_snapshot", return_value={}))

    def meta(self, key, **content):
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(content)))

    def project(self, card, *, owner=WEEK, visible=None, records=()):
        row = dict(kind="vote", topic_id="900", week=owner, number=1)
        draft = dict(kind="review", topic_id="900", draft_id=3)
        tasks = dict(waiting=[row, draft], followup=[])
        cards = [dict(card, topic_id="900", number=1)] if card else []
        before = deepcopy(cards)
        writes = self.conn.total_changes
        evidence.enrich(tasks, cards=cards, visible={"900": visible or {}}, week=WEEK,
                        conn=self.conn, records=records)
        self.assertEqual(self.conn.total_changes, writes)
        self.assertEqual(cards, before)
        self.assertEqual(tasks, {"waiting": [row, dict(kind="review", topic_id="900", draft_id=3)], "followup": []})
        self.assertNotIn("PRIVATE", str(tasks))
        return row

    def test_answer_to_review_leaves_payment_on_original_floor(self):
        signal = requests.replay(requests.observe(requests.post(7, "请验收 M1 并拨付第二笔资金。"),
                                                 requests.post(9, "谢谢！")),
                                 publications=[dict(floor=8, request_floor="7", decision="通过评审")])
        signal.update(internal_note="PRIVATE", request_summary="PRIVATE_MULTIPLE_POSTS")
        row = self.project(dict(bucket="in_progress", execution=signal, floor=9),
                           visible=dict(latest_op_floor=9, latest_op_content="谢谢！"))
        focus = row["focus"]
        self.assertEqual((focus["code"], focus["floor"]), ("acceptance", 7))
        self.assertIn("M1", focus["excerpt"])
        self.assertNotIn("谢谢", str(focus))
        self.assertEqual(focus["matters"], [dict(floor=7, origin_floor=None, kind="payment", status="open",
                                                  excerpt=focus["excerpt"], review_reply_floor=8,
                                                  funding_reply_floor=None)])

    def test_multiple_floors_and_supplement_no_keyed_title_or_vote_guess(self):
        signal = dict(scene="final", request_floor="14", payment_requested=False, request_summary="PRIVATE",
                      review_items=[
                          dict(floor="14", kind="supplement", summary="补件材料", origin_floor="5",
                               matters={"review": "open", "change": "acknowledged", "other": "PRIVATE"}),
                          dict(floor="9", summary="请款，等待补件", matters={"payment": "waiting"}),
                          dict(floor="6", summary="问题\n内部备注：PRIVATE", matters={"question": "open"}),
                          dict(floor="5", summary="PRIVATE_OLD", matters={"review": "handled"})])
        row = self.project(dict(bucket="in_progress", execution=signal, stale=True))
        focus = row["focus"]
        self.assertEqual((focus["code"], focus["stale"], focus["floor"]), ("supplement", True, 14))
        self.assertEqual([(m["floor"], m["kind"], m["status"]) for m in focus["matters"]], [
            (14, "review", "open"), (14, "change", "acknowledged"),
            (9, "payment", "waiting"), (6, "question", "open")])
        self.assertEqual(focus["matters"][0]["origin_floor"], 5)
        self.assertEqual(focus["matters"][2]["excerpt"], "请款，等待补件")

    def test_missing_request_floor_does_not_borrow_a_courtesy(self):
        ctx = dict(request_floor="", scene="milestone", primary_summary="PRIVATE",
                   review_items=[dict(summary="PRIVATE", matters={"payment": "open"})])
        focus = self.project(dict(bucket="in_progress", floor=10, execution=ctx),
                             visible=dict(latest_op_floor=10, latest_op_content="谢谢！"))["focus"]
        self.assertEqual((focus["floor"], focus["excerpt"]), (None, ""))
        self.assertEqual((focus["matters"][0]["floor"], focus["matters"][0]["excerpt"]), (None, ""))
        self.assertNotIn("谢谢", str(focus))

    def test_no_extra_reminder_for_open_ballot_terminal_project_or_non_open_payment(self):
        for state, closed, terminal in [("open", False, False), ("open", True, True), ("waiting", True, False),
                                        ("acknowledged", True, False), ("handled", True, False)]:
            with self.subTest(state=state, closed=closed, terminal=terminal):
                tasks = dict(vote=[], waiting=[], followup=[])
                context = dict(review_items=[dict(floor=5, matters={"payment": state})],
                               payment_requested=True, terminal=terminal)
                card = dict(topic_id="900", title="示例", bucket="in_progress", number=1,
                            closed=closed, execution=context)
                evidence.enrich(tasks, cards=[card], visible={}, week=WEEK, conn=self.conn,
                                records=[], member=committee_contract.LIAISON)
                self.assertFalse(any(tasks.values()))

    def test_original_material_survives_cross_week_without_new_posts(self):
        agenda_rounds.write(self.conn, "900", PREVIOUS, dict(
            bucket="in_progress", number=1, floor=7, body="b", latest_hash="h", execution_materials={"7": "g"}))
        self.meta("panel_posts:900", body="提案", body_hash="b", update="阶段材料", latest_hash="h", floor=7)
        self.meta("committee_continuation:" + WEEK, **{"900": dict(week=PREVIOUS, cached_only=True)})
        self.snapshot.return_value = {"900": [dict(floor=7, text="PRIVATE_NEW_VERSION")]}
        card = dict(bucket="in_progress", review_week=PREVIOUS)
        row = self.project(card, owner=PREVIOUS)
        self.assertEqual((row["week"], row["material_week"]), (PREVIOUS, WEEK))
        self.assertIn(PREVIOUS, row["continuation"])
        self.assertEqual((row["focus"]["floor"], row["focus"]["excerpt"]), (7, "阶段材料"))
        self.assertTrue(row["focus"]["stale"])
        self.meta("panel_posts:900", body_hash="b", latest_hash="edited", floor=7, update="PRIVATE")
        self.assertEqual(self.project(card, owner=PREVIOUS)["focus"]["excerpt"], "")

    def test_minutes_only_entry_ignores_newer_card_with_same_topic(self):
        prior = dict(week=PREVIOUS, topic_id="900", phase="in_progress", current_floor=7,
                     execution=dict(scene="final", request_floor="7", primary_summary="最终验收"))
        row = self.project(dict(bucket="in_progress", execution=dict(scene="progress", primary_summary="PRIVATE")),
                           owner=PREVIOUS, visible=dict(latest_op_floor=9, latest_op_content="PRIVATE"),
                           records=[prior])
        self.assertEqual(row["material_week"], PREVIOUS)
        self.assertEqual((row["focus"]["code"], row["focus"]["floor"]), ("acceptance", 7))

    def test_restarted_round_cannot_supply_an_older_minutes_entry(self):
        agenda_rounds.write(self.conn, "900", WEEK, dict(bucket="in_progress", number=2, floor=9))
        self.meta("panel_posts:900", floor=9, update="PRIVATE_NEWER")
        current = dict(topic_id="900", week=WEEK, phase="in_progress", round_number=2, current_floor=9)
        row = self.project(dict(bucket="in_progress", floor=9), records=[current])
        self.assertIsNone(row["focus"]["floor"])
        self.assertEqual(row["focus"]["excerpt"], "")

    def test_pending_uses_last_question_or_substantive_reply(self):
        self.meta(pending_timeout._PREFIX + "900", last_question=dict(floor=4, text="请补充清单"))
        card = dict(bucket="pending")
        for floor, excerpt in [(1, "请补充清单"), (7, "提交清单")]:
            self.snapshot.return_value = {"900": [dict(floor=7, text="提交清单"), dict(floor=9, text="谢谢！")]}
            agenda_rounds.write(self.conn, "900", WEEK, dict(bucket="pending", number=1, floor=9,
                                                             applicant_materials={str(floor): "d"}))
            focus = self.project(card)["focus"]
            self.assertEqual((focus["code"], focus["floor"], focus["excerpt"]),
                             ("supplement", max(4, floor), excerpt))

    def test_proposals_use_short_public_quotes_and_one_batched_read(self):
        cards = [dict(topic_id=str(i), bucket="pre_review", number=1) for i in range(1, 81)]
        tasks = dict(vote=[dict(kind="vote", week=WEEK, topic_id=c["topic_id"], number=1) for c in cards])
        self.snapshot.return_value = {c["topic_id"]: [dict(floor=1, text="提案" * 200)] for c in cards}
        calls = []
        self.conn.set_trace_callback(calls.append)
        evidence.enrich(tasks, cards=cards, visible={}, week=WEEK, conn=self.conn, records=[])
        self.assertEqual(len(calls), 1)
        self.snapshot.assert_called_once_with()
        for task in tasks["vote"]:
            self.assertEqual(task["focus"]["code"], "proposal")
            self.assertEqual(task["focus"]["floor"], 1)
            self.assertLessEqual(len(task["focus"]["excerpt"]), 191)
