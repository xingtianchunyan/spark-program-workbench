"""The unified weekly minutes preserve source identities and the original votes."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import agenda_rounds, business_records, live_meeting, meeting_drafts, minutes_view, weekly_minutes
from spark_web.storage import Store, utcnow


WEEK, NEXT = "2026-12-09", "2026-12-16"
A, B, C = "hanssen", "zz_tovarishch", "yixiu.ckbfans.bit"
HOST = "xingtianchunyan"


def resolution(topic, decision="拒绝", **fields):
    return dict(project="Project " + topic, decision=decision,
                main_post_url=("https://talk.nervos.org/t/slug/" + topic if topic else ""), **fields)


class MinutesView(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "db.sqlite")
        self.cards = {str(i): dict(title="Topic " + str(i), bucket=bucket, latest_op_floor=1)
                      for i, bucket in enumerate(("pending", "pre_review", "in_progress", "submitted"), 1)}
        self.sync()

    def sync(self, week=WEEK):
        with self.store.transaction() as db:
            agenda_rounds.sync(db, week, self.cards, [], utcnow())

    def vote(self, topic, decision, note="", members=(A, B), week=WEEK):
        for member in members:
            self.store.save_meeting_opinion(topic, week, member, decision, note)

    def confirm(self, topic, **fields):
        with self.store.transaction() as db:
            weekly_minutes.confirm(db, topic, WEEK, HOST, fields, utcnow())

    def view(self, meetings=(), pre=()):
        originals = deepcopy(list(meetings))
        records = business_records.project(self.store, originals, pre)
        before = deepcopy((originals, records))
        result = minutes_view.build(originals, records)
        self.assertEqual((originals, records), before)
        return result, originals, records

    def rows(self, **kwargs):
        groups, _, _ = self.view(**kwargs)
        return {r["topic_id"]: r for r in groups[0]["rows"]}

    def test_one_week_with_manual_host_and_async_rows_and_their_exact_sources(self):
        self.vote("1", "拒绝", "原话")
        self.vote("2", "拒绝", "理由")
        self.vote("3", "通过", "同意支付 40% 中期款")
        self.confirm("3", decision="反馈", note="请提供进展。")
        manual = [dict(id="m", date="2026-12-15", resolutions=[resolution("1", "待定", note="书面决议")]),
                  dict(id="old", date="2026-12-08", resolutions=[])]
        result, originals, records = self.view(manual)
        self.assertEqual([g["week"] for g in result], [WEEK, "2026-12-02"])
        self.assertEqual(result[0]["end"], "2026-12-15")
        self.assertEqual(result[0]["meeting_ids"], ["m", "async-" + WEEK])
        rows = result[0]["rows"]
        self.assertEqual([(r["source"], r["decision"]) for r in rows],
                         [("host", "反馈"), ("manual", "待定"), ("async", "拒绝")])
        self.assertTrue(all(r["selectable"] for r in rows))
        self.assertFalse(rows[1]["confirmable"])
        self.assertEqual(rows[1]["majority"], "拒绝")
        self.assertEqual(rows[1]["note"], "书面决议")
        self.assertEqual(next(r for r in records if r["topic_id"] == "1")["opinions"][0]["note"], "原话")
        for row in rows:
            self.assertNotIn("opinions", row)
            src = next(m for m in originals if m["id"] == row["meeting_id"])
            res = meeting_drafts.validated_resolution(src, src["id"], row["resolution_index"],
                                                      row["resolution_fingerprint"], row["topic_id"])
            self.assertEqual(res["decision"], row["decision"])
        self.assertEqual(self.view(manual)[0], result)

    def test_mixed_round_labels_and_missing_links_do_not_lose_manual_records(self):
        self.vote("1", "待定")
        entries = [resolution("1", round="R1"), resolution("2", round="第 1 轮"),
                   resolution("2", round="2"), resolution(""), resolution("")]
        groups, _, _ = self.view([dict(id="m", date=WEEK, resolutions=entries)])
        rows = groups[0]["rows"]
        self.assertEqual(len(set(r["key"] for r in rows)), 6)
        self.assertEqual((rows[0]["topic_id"], rows[0]["phase"]), ("3", "in_progress"))
        self.assertFalse(rows[0]["selectable"])
        rows = rows[1:]
        self.assertTrue(all(r["source"] == "manual" for r in rows))
        self.assertEqual([r["round"] for r in rows], ["1", "1", "2", "", ""])
        self.assertEqual([r["selectable"] for r in rows], [True, False, True, False, False])
        self.assertEqual(rows[3]["status"], "待关联")

    def test_manual_conflicts_and_empty_feedback_require_review(self):
        entries = [resolution("1", "待定", round="R1"), resolution("2", "反馈"),
                   resolution("3", "反馈", note="暂无沟通"), resolution("4", "拒绝", round="01")]
        later = [resolution("1", "拒绝", round="1"), resolution("4", "拒绝", round="第 1 轮")]
        rows = self.rows(meetings=[dict(id="a", date=WEEK, resolutions=entries),
                                   dict(id="b", date="2026-12-15", resolutions=later)])
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["topic_id"] for r in rows.values() if r["selectable"]], ["4"])
        self.assertIn("不同人工决议", rows["1"]["reason"])
        self.assertIn("进展反馈", rows["2"]["reason"])
        self.assertEqual(rows["3"]["status"], "无需回复")

    def test_no_reply_in_weekly_prose_stays_out_of_selection(self):
        entries = [resolution("1", "反馈", note="本周暂无沟通，无需回复。"),
                   resolution("2", "反馈", note="内部记录，本轮无需回复。"),
                   resolution("3", "反馈", note="并非无需回复，请补充测试结果。")]
        rows = self.rows(meetings=[dict(id="a", date=WEEK, resolutions=entries)])
        self.assertEqual([rows[key]["status"] for key in ("1","2","3")], ["无需回复","无需回复","可起草"])

    def test_no_majority_risky_majority_and_changed_opinions(self):
        self.vote("1", "", "我倾向通过", (A,))
        self.vote("2", "通过", "预算 500 美元")
        self.vote("3", "拒绝", members=(A,))
        self.vote("3", "待定", members=(B,))
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertFalse(any(r["selectable"] or r["decision"] for r in rows.values()))
        self.assertEqual([k for k, r in rows.items() if r["confirmable"]], ["3", "2"])
        self.assertFalse(rows["3"]["majority"])
        self.assertEqual(rows["3"]["status"], "待定论 · 需回复")
        self.assertEqual(rows["2"]["majority"], "通过")
        self.assertFalse(rows["2"]["budget"])
        self.vote("2", "通过", "压缩预算", (B,))
        changed = self.rows()["2"]
        self.assertEqual(changed["key"], rows["2"]["key"])
        self.assertNotEqual(changed["revision"], rows["2"]["revision"])
        self.confirm("2", decision="有条件通过", budget="400")
        final = self.rows()["2"]
        self.assertTrue(final["selectable"])
        self.assertEqual((final["key"], final["budget"]), (changed["key"], "400"))
        self.assertNotEqual(final["revision"], changed["revision"])

    def test_ballots_cannot_silently_supersede_a_confirmed_grant(self):
        self.vote("2", "通过")
        self.confirm("2", decision="有条件通过", budget="400", note="仅压缩预算")
        self.vote("2", "拒绝")
        self.sync()
        groups, _, records = self.view()
        row = next(r for r in groups[0]["rows"] if r["topic_id"] == "2")
        self.assertFalse(row["selectable"] or row["decision"] or row["budget"])
        self.assertTrue(row["confirmable"])
        self.assertEqual(row["majority"], "拒绝")
        record = next(r for r in records if r["topic_id"] == "2")
        old = next(h for h in record["history"] if h.get("confirmed_by") == HOST)
        self.assertEqual((old["outcome"], old["budget"], old["summary"]), ("有条件通过", "400", "仅压缩预算"))
        with self.store.read_snapshot() as db:
            self.assertFalse(weekly_minutes.settled(db, "2", WEEK))
        self.confirm("2", decision="拒绝", note="核对后拒绝")
        self.assertTrue(self.rows()["2"]["selectable"])

    def test_recalculated_summary_does_not_reuse_obsolete_pending_text(self):
        with patch.object(weekly_minutes, "automatic", return_value=None):
            self.vote("1", "待定", "请补充运行记录")
        self.sync()
        _, _, records = self.view()
        self.assertIn("待会议核对", records[0]["history"][0]["summary"])
        self.assertEqual(records[0]["summary"], "请补充运行记录")

    def test_minority_without_any_meeting_and_legacy_without_a_known_phase(self):
        self.vote("9", "拒绝", members=(A,))
        groups, originals, _ = self.view()
        self.assertFalse(originals)
        self.assertEqual(groups[0]["meeting_ids"], [])
        self.assertFalse(groups[0]["rows"][0]["confirmable"])
        self.vote("9", "拒绝", members=(B,))
        row = self.rows()["9"]
        self.assertFalse(row["decision"] or row["selectable"] or row["confirmable"])
        self.assertEqual((row["majority"], row["status"]), ("拒绝", "历史记录"))

    def test_legacy_pre_review_requires_evidence_and_explicit_confirmation(self):
        self.vote("9", "拒绝", "不同意")
        pre = [dict(topic_id="9", week=WEEK, title="Legacy")]
        row = self.rows(pre=pre)["9"]
        self.assertTrue(row["legacy_pre_review"] and row["confirmable"])
        self.assertFalse(row["selectable"])
        self.assertFalse(self.store.query("SELECT * FROM agenda_rounds WHERE topic_id='9'"))
        with self.store.transaction() as db:
            minutes_view.prepare_legacy_round(db, row, WEEK)
            weekly_minutes.confirm(db, "9", WEEK, HOST, dict(note="建议重新申请"), utcnow())
            with self.assertRaises(ValueError):
                minutes_view.prepare_legacy_round(db, row, WEEK)
        final = self.rows(pre=pre)["9"]
        self.assertEqual((final["key"], final["source"]), (row["key"], "host"))
        self.assertTrue(final["selectable"])
        self.assertFalse(final["legacy_pre_review"])

    def test_host_has_priority_over_concurrent_ballots_and_can_defer(self):
        room = live_meeting.action(self.store, HOST, WEEK, dict(action="start", topics=["1"]))
        self.vote("1", "拒绝")
        row = self.rows()["1"]
        self.assertEqual(row["status"], "会议中")
        self.assertFalse(row["selectable"] or row["confirmable"])
        live_meeting.action(self.store, HOST, WEEK, dict(action="end", session_id=room["session_id"],
                                                        revision=room["revision"], force=True))
        after = self.rows()["1"]
        self.assertEqual(after["status"], "已暂缓")
        self.assertFalse(after["selectable"])
        self.assertTrue(after["confirmable"])

    def test_inheritance_warnings_and_restarted_rounds_are_not_new_decisions(self):
        self.vote("1", "拒绝")
        self.vote("2", "待定")
        self.cards["1"]["latest_op_floor"] = 4
        self.cards["2"]["latest_op_floor"] = 2
        self.sync()
        result, _, records = self.view()
        self.assertFalse(any(r["selectable"] for r in result[0]["rows"]))
        self.assertIn("申请人", self.rows()["2"]["reason"])
        restarted = [r for r in result[0]["rows"] if r["topic_id"] == "1"]
        self.assertEqual({r["round"] for r in restarted}, {"1", "2"})
        old = next(r for r in restarted if r["past_round"])
        self.assertEqual((old["majority"], old["decision"]), ("拒绝", ""))
        self.assertEqual(len(next(r for r in records if r["topic_id"] == "1")["past_rounds"][0]["items"]), 2)
        self.vote("1", "待定")
        self.sync(NEXT)
        carried = self.rows()["1"]
        self.assertEqual((carried["source"], carried["decision"]), ("carried", "待定"))
        self.assertFalse(carried["selectable"] or carried["confirmable"])

    def test_existing_drafts_publications_and_no_reply_are_blocked(self):
        self.vote("1", "待定")
        self.vote("2", "拒绝")
        self.vote("3", "通过", "暂无沟通")
        self.confirm("3", decision="反馈", note="暂无沟通")
        for topic in ("1", "2"):
            draft = self.store.save_review_draft(topic, topic, "", "reply", "text", reply_week=WEEK)
        doc = self.store.mark_review_draft(draft, HOST)
        post = dict(id=17, post_number=2, url="https://talk.nervos.org/t/2/2", created_at=WEEK)
        self.store.set_draft_publication(draft, doc["revision"], HOST, post)
        rows = self.rows(meetings=[dict(id="m", date=WEEK, resolutions=[resolution("4", "通过")])])
        self.assertEqual({k: r["status"] for k, r in rows.items()},
                         {"1": "已起草", "2": "已发布", "3": "无需回复", "4": "待核对"})
        self.assertFalse(any(r["selectable"] for r in rows.values()))
        self.assertFalse(rows["1"]["confirmable"] or rows["2"]["confirmable"])


if __name__ == "__main__":
    unittest.main()
