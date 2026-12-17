"""Weekly projections are read-only. All authoritative events live in the store."""
import json
from pathlib import Path
import tempfile
import unittest

from spark_web import agenda_rounds, business_records, meeting_drafts, weekly_minutes
from spark_web.storage import Store, ReviewConflict, utcnow

WEEK, NEXT, LATER = "2026-12-09", "2026-12-16", "2026-12-23"
A, B, C = "hanssen", "zz_tovarishch", "yixiu.ckbfans.bit"
HOST = "xingtianchunyan"


class WeeklyMinutes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "fixture.db")
        self.cards = {str(i): dict(bucket=bucket, title=bucket + " project", latest_op_floor=1)
                      for i, bucket in enumerate(("in_progress", "pending", "pre_review", "submitted"), 1)}
        self.sync(WEEK)

    def sync(self, week):
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, week, self.cards, [], utcnow())

    def vote(self, topic, decision, note="", members=(A, B), week=WEEK):
        for person in members:
            self.store.save_meeting_opinion(topic, week, person, decision, note)

    def confirm(self, topic, **data):
        with self.store.transaction() as conn:
            return weekly_minutes.confirm(conn, topic, WEEK, HOST, data, utcnow())

    def settled(self, topic, week=WEEK):
        with self.store.read_snapshot() as conn:
            return weekly_minutes.settled(conn, topic, week)

    def rows(self, week=WEEK):
        return weekly_minutes.meeting(self.store, "async-" + week)["resolutions"]

    def test_all_stages_are_recorded_and_unchanged_reviews_are_not_redrafted(self):
        self.vote("1", "通过", "M1 通过评审")
        self.vote("2", "待定", "需要补充交付物")
        self.vote("3", "拒绝")
        self.vote("4", "待定")
        self.sync(WEEK)
        self.assertEqual([r["decision"] for r in self.rows()], ["通过评审", "待定", "拒绝", "待定"])
        self.assertTrue(all(self.settled(t) for t in self.cards))
        self.sync(NEXT)
        self.sync(NEXT)
        self.assertEqual(len(self.store.query("SELECT * FROM async_minutes")), 4)
        self.assertFalse(self.store.query("SELECT * FROM meeting_opinions WHERE week=?", (NEXT,)))
        self.assertEqual(self.rows(NEXT), [])
        self.assertFalse(self.settled("1", NEXT))
        self.assertTrue(self.settled("2", NEXT))
        self.assertTrue(self.settled("3", NEXT))
        self.assertEqual(self.store.agenda_context("1", NEXT)["number"], 2)
        self.assertFalse(self.store.meeting_opinions("1", NEXT))
        meetings = []
        for _ in range(2):
            business_records.project(self.store, meetings)
        self.assertEqual(len(meetings), 2)
        nxt = next(m for m in meetings if m["id"] == "async-" + NEXT)
        self.assertEqual([r["topic_id"] for r in nxt["async_entries"]], ["2", "3"])
        self.assertFalse(any(r["tasks"] for r in nxt["async_entries"]))
        self.assertTrue(all(r["origin_week"] == WEEK for r in nxt["async_entries"]))
        plan = meeting_drafts.plan_opinion_drafts(NEXT, self.store.weekly_meeting_opinions(NEXT),
            templates={}, topic_loader=self.fail, draft_guard=self.fail)
        self.assertEqual(plan["ready"], 0)
        self.assertEqual(plan["skipped"], 3)

    def test_budget_disputes_are_never_auto_filled_and_host_survives_sync(self):
        self.vote("3", "通过", "保留差分火焰图，500 USD", (A,))
        self.vote("3", "通过", "去掉火焰图，400 USD", (B,))
        self.vote("3", "拒绝", "不支持", (C,))
        self.assertFalse(self.settled("3"))
        self.assertFalse(self.rows())
        pending = next(row for row in business_records.project(self.store, []) if row["topic_id"] == "3")
        self.assertTrue(pending["requires_discussion"])
        self.assertNotIn("起草正式回复", pending["tasks"])
        with self.store.read_snapshot() as conn:
            self.assertFalse(weekly_minutes.suggested_note(conn, "3", WEEK))
        for bad in ("", "-1", "500 美元", "0", "1.234", "400\n500", None, True):
            with self.assertRaises(ValueError):
                self.confirm("3", decision="有条件通过", budget=bad)
        with self.assertRaises(ValueError):
            self.confirm("3", decision="拒绝")
        payload = dict(decision="有条件通过", budget="400", note="仅调整预算。")
        first = self.confirm("3", **payload)
        self.sync(WEEK)
        self.assertEqual(self.confirm("3", **payload), first)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]["budget"], "400")
        self.assertNotIn("火焰图", str(self.rows()[0]))
        self.assertTrue(self.settled("3"))
        self.assertEqual(len([s for s in self.store.query("SELECT opinions FROM async_minutes")
                              if json.loads(s["opinions"]).get("confirmed_by")]), 1)
        self.sync(NEXT)
        self.sync(LATER)
        for week in (NEXT, LATER):
            self.assertFalse(self.rows(week))
            self.assertTrue(self.settled("3", week))
            self.assertEqual(self.store.agenda_context("3", week)["carried_resolution"]["budget"], "400")

    def test_already_open_week_upgrades_frozen_votes_without_erasing_new_submissions(self):
        self.vote("1", "通过", "已收到周报")
        self.vote("2", "拒绝")
        self.sync(NEXT)
        with self.store.transaction() as conn:
            # Restore previous release's inherited in-progress state and lack
            # of a projected pending resolution, as if the week had begun.
            info = agenda_rounds.read(conn, "1", NEXT)
            info.update(number=1, parent=WEEK, inherited=[
                {**r, "origin_week": WEEK} for r in agenda_rounds.effective(conn, "1", WEEK)])
            agenda_rounds.write(conn, "1", NEXT, info)
            pending = agenda_rounds.read(conn, "2", NEXT)
            pending.pop("carried_resolution")
            agenda_rounds.write(conn, "2", NEXT, pending)
            conn.execute("DELETE FROM async_minutes WHERE topic_id='2'")
        self.vote("1", "待定", "实际提交", members=(C,), week=NEXT)
        self.sync(NEXT)
        self.sync(NEXT)
        self.assertEqual(self.store.agenda_context("1", NEXT)["number"], 2)
        self.assertEqual([i["note"] for i in self.store.meeting_opinions("1", NEXT)], ["实际提交"])
        self.assertTrue(self.settled("2", NEXT))
        self.assertFalse(self.rows(NEXT))
        meetings = [dict(id="manual", date=NEXT, resolutions=[], transcript="保留")]
        business_records.project(self.store, meetings)
        self.assertEqual(meetings[0]["transcript"], "保留")
        self.assertTrue(any(m["id"] == "async-"+NEXT for m in meetings))

    def test_motion_changes_and_deferred_topics_do_not_generate(self):
        self.vote("2", "拒绝")
        before = self.rows()[0]
        self.vote("2", "", "我支持这个项目", (C,))
        self.assertFalse(self.settled("2"))
        self.assertFalse(self.rows())
        self.vote("2", "待定", members=(C,))
        self.assertFalse(self.settled("2"))
        self.vote("2", "拒绝", members=(C,))
        self.assertTrue(self.settled("2"))
        with self.store.transaction() as conn:
            weekly_minutes.defer(conn, "2", WEEK)
        self.sync(WEEK)
        self.assertFalse(self.settled("2"))
        self.assertFalse(self.rows())
        self.sync(NEXT)
        self.assertFalse(self.settled("2", NEXT))
        with self.assertRaises(ReviewConflict):
            self.store.save_review_draft("2", "T", "", "sample", "stale", reply_week=WEEK,
                basis={"meeting_id": "async-"+WEEK, "resolution": before})

    def test_applicant_update_and_restarts_block_stale_minutes(self):
        self.vote("3", "通过")
        self.confirm("3", decision="通过", budget="450")
        self.cards["3"]["latest_op_floor"] = 4
        self.sync(WEEK)
        self.assertFalse(self.settled("3"))
        self.assertFalse(self.rows())
        self.confirm("3", decision="通过", budget="400")
        self.assertEqual(self.rows()[0]["budget"], "400")
        self.store.restart_agenda("3", WEEK, self.store.agenda_context("3", WEEK)["token"], HOST)
        self.assertFalse(self.rows())
        self.assertFalse(self.settled("3"))
        self.assertEqual(len(self.store.agenda_context("3", WEEK)["past"]), 1)

    def test_in_progress_cannot_become_a_grant_or_an_implicit_checkout(self):
        self.vote("1", "通过", "同意支付 40% 中期款")
        self.assertFalse(self.rows())
        self.assertFalse(self.settled("1"))
        for bad in ({"decision": "通过", "budget": "400"}, {"decision": "关闭"}, {"decision": "反馈"}):
            with self.assertRaises(ValueError):
                self.confirm("1", **bad)
        self.confirm("1", decision="反馈", note="暂无沟通")
        projected = next(row for row in business_records.project(self.store, []) if row["topic_id"] == "1")
        self.assertFalse(projected["tasks"])
        plan = meeting_drafts.plan_meeting_drafts(weekly_minutes.meeting(self.store, "async-" + WEEK),
                                                  templates={}, topic_loader=self.fail, post_matcher=self.fail)
        self.assertEqual(plan["skipped"], 1)
        self.assertEqual(plan["ready"], 0)

    def test_no_ballots_can_record_communication_without_inventing_votes(self):
        response = self.confirm("1", decision="待定论")
        self.assertEqual(self.confirm("1", decision="待定论"), response)
        self.assertEqual(response["resolution_index"], 0)
        self.sync(WEEK)
        self.assertFalse(self.settled("1"))
        self.assertEqual([r["decision"] for r in self.rows()], ["待定论"])
        original, = self.store.query("SELECT * FROM async_minutes")
        saved = json.loads(original["opinions"])
        self.assertEqual((saved["items"], saved["votes"], saved["confirmed_majority"]), ([], {}, False))
        self.assertEqual((saved["confirmed_by"], original["fingerprint"]), (HOST, ""))
        self.assertFalse(self.store.meeting_opinions("1", WEEK))
        with self.store.transaction() as db:
            weekly_minutes.defer(db, "1", WEEK)
        self.assertFalse(self.rows())
        self.confirm("1", decision="提醒更新")
        self.assertTrue(self.settled("1"))
        self.confirm("2", decision="暂无沟通")
        self.assertTrue(self.settled("2"))
        self.assertEqual([r["decision"] for r in self.rows()], ["提醒更新", "暂无沟通"])
        self.assertFalse(self.store.query("SELECT * FROM meeting_opinions"))
        with self.assertRaises(ValueError):
            self.confirm("3", decision="暂无沟通")
        self.sync(NEXT)
        self.assertFalse(self.settled("1", NEXT))

    def test_interim_does_not_close_the_round_or_erase_the_next_majority(self):
        self.vote("1", "通过", "M1 通过评审", members=(A,))
        with self.assertRaises(ValueError):
            self.confirm("1", decision="同意拨款", budget="40%")
        self.confirm("1", decision="待定论")
        self.assertFalse(self.settled("1"))
        self.vote("1", "通过", "M1 通过评审", members=(B,))
        self.assertEqual([r["decision"] for r in self.rows()], ["通过评审"])
        self.assertTrue(self.settled("1"))
        self.assertEqual(len(self.store.meeting_opinions("1", WEEK)), 2)
        self.assertEqual([r["outcome"] for r in self.store.query("SELECT outcome FROM async_minutes ORDER BY id")],
                         ["待定论", "通过评审"])

    def test_empty_interim_is_retired_on_restart_and_does_not_save_extraneous_notes(self):
        self.confirm("1", decision="待定论", note="仅供内部：不要记录这个金额 400 USD")
        self.assertEqual(self.rows()[0]["note"], "")
        prior, = self.store.query("SELECT summary, opinions FROM async_minutes")
        self.assertEqual(prior["summary"], "")
        self.assertNotIn("400", prior["opinions"])
        self.store.restart_agenda("1", WEEK, self.store.agenda_context("1", WEEK)["token"], HOST)
        self.sync(WEEK)
        self.assertFalse(self.rows())
        self.assertFalse(self.settled("1"))
        record = next(row for row in business_records.project(self.store, []) if row["topic_id"] == "1")
        self.assertFalse(record["outcome"])
        self.assertEqual(record["round_number"], 2)
        self.assertEqual(record["history"][0]["outcome"], "待定论")
        self.assertEqual(self.confirm("1", decision="待定论")["round"], "2")
        self.cards["1"]["latest_op_floor"] = 2
        self.sync(WEEK)
        self.assertFalse(self.rows())
        self.assertFalse(self.settled("1"))

    def test_host_must_confirm_the_direction_and_explicit_payment(self):
        self.vote("1", "通过", "同意拨款 40%")
        self.assertFalse(self.rows())
        for decision, budget in [("通过评审", "40%"), ("同意拨款", ""), ("通过评审 + 同意拨款", "120%"),
                                 ("未通过评审", ""), ("待定论", ""), ("关闭", ""), ("", "")]:
            with self.subTest(decision=decision), self.assertRaises(ValueError):
                self.confirm("1", decision=decision, budget=budget, note="同意拨款 40%")
        self.confirm("1", decision="通过评审 + 同意拨款", budget="40%")
        self.sync(WEEK)
        row, = self.rows()
        self.assertEqual((row["decision"], row["budget"]), ("通过评审 + 同意拨款", "40%"))
        self.vote("1", "拒绝", "缺少运行日志")
        for decision in ("通过评审", "同意拨款", "完成", "未通过评审"):
            with self.subTest(decision=decision), self.assertRaises(ValueError):
                self.confirm("1", decision=decision, budget="400" if decision == "同意拨款" else "",
                             note="仅供内部：缺少运行日志")
        self.confirm("1", decision="未通过评审", note="请补充运行日志。\n仅供内部：下周复核")
        row, = self.rows()
        self.assertEqual((row["decision"], row["note"]), ("未通过评审", "请补充运行日志。"))

    def test_invalidated_earlier_project_does_not_break_other_completed_draft(self):
        self.vote("2", "待定")
        self.vote("3", "拒绝")
        res = self.rows()[1]
        self.store.save_review_draft("3", "T", "", "sample", "draft", reply_week=WEEK,
            basis={"meeting_id": "async-"+WEEK, "resolution_index": 1, "resolution": res})
        self.vote("2", "拒绝", members=(A,))
        self.assertEqual(self.rows(), [res])
        records = business_records.project(self.store, [])
        row = next(r for r in records if r["topic_id"] == "3")
        self.assertFalse(row["drafts"][0]["reasons"])
        self.vote("3", "待定", members=(A,))
        row = next(r for r in business_records.project(self.store, []) if r["topic_id"] == "3")
        self.assertIn("会议决议已变化", row["drafts"][0]["reasons"])


if __name__ == "__main__":
    unittest.main()
