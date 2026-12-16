"""Read the exact weekly index through the committee.read allowlist, offline."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

from spark_web import (agenda_rounds, legacy, mcp_tools, mcp_weekly as api,
                       minutes_edit, project_tracking, weekly_minutes, weekly_roster)
from spark_web.storage import PRE_REVIEW_META_PREFIX, Store, utcnow

OLD, WEEK = "2026-12-02", "2026-12-09"
HOST = "xingtianchunyan"
A, B = "hanssen", "zz_tovarishch"


def resolution(topic, decision, **fields):
    return dict(project="Project " + topic, decision=decision,
                main_post_url="https://talk.nervos.org/t/" + topic if topic else "", **fields)


class WeeklyTools(TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        with patch.object(Store, "import_legacy_once"):
            self.store = Store(Path(tmp) / "work.db")
        self.meetings = []
        self.classified = {}
        self.enterContext(patch.object(legacy, "load_data", return_value={"meetings": self.meetings}))
        self.enterContext(patch.object(legacy, "load_cache", return_value={"classified": self.classified}))
        self.enterContext(patch.object(project_tracking, "load", return_value={}))
        self.enterContext(patch.object(mcp_tools, "current", return_value=WEEK))

    def read(self, func, *args, **kwargs):
        with self.store.read_snapshot() as db:
            db.execute("PRAGMA query_only=ON")
            result = func(db, *args, **kwargs)
            self.assertEqual(db.total_changes, 0)
            return result

    def sync(self, topic, bucket, week=WEEK, floor=1):
        with self.store.transaction() as db:
            agenda_rounds.sync(db, week, {topic: dict(title="Topic " + topic, bucket=bucket,
                                                       latest_op_floor=floor)}, [], utcnow())

    def votes(self, topic, decision, note="", week=WEEK):
        for member in (A, B):
            self.store.save_meeting_opinion(topic, week, member, decision, note)

    def confirm(self, topic, **kwargs):
        with self.store.transaction() as db:
            weekly_minutes.confirm(db, topic, WEEK, HOST, kwargs, utcnow())

    def test_date_normalization_and_exact_paging_including_unlinked_imports(self):
        self.meetings.append(dict(id="doc", date="2026-12-08",
                                  resolutions=[resolution("", "待定") for _ in range(11)]))
        result = self.read(api.rows, "2026.12.08")
        self.assertEqual((result["week"], result["end"], result["total"], result["next_offset"]),
                         (OLD, "2026-12-08", 11, 10))
        last = self.read(api.rows, "2026-12-03", offset=10)
        self.assertIsNone(last["next_offset"])
        rows = result["items"] + last["items"]
        self.assertEqual(len(set(r["row_id"] for r in rows)), 11)
        for row in rows:
            self.assertEqual(row["status"], "待关联")
            self.assertFalse(row["selectable"] or row["suggested_template"])
        with self.assertRaises(ValueError):
            self.read(api.detail, rows[0]["row_id"], WEEK)
        for invalid in ("2026-12-32", "today", "2026-12-08T02:11", "20261208", "9999-12-31", None):
            with self.assertRaises(ValueError):
                self.read(api.rows, invalid)
        with self.assertRaises(ValueError):
            self.read(api.rows, topic_id="0")
        with self.assertRaises(ValueError):
            self.read(api.rows, offset=-1)
        self.assertEqual(self.read(api.rows)["total"], 0)

    def test_host_order_quiet_board_manual_override_and_original_votes(self):
        self.classified.update(in_progress=[dict(id=1, title="One"), dict(id=2, title="Two")],
                               pending=[dict(id=3, title="Three")])
        with self.store.transaction() as db:
            weekly_roster.capture(db, WEEK, host=["2", "1", "3", "4"])
        self.sync("4", "pre_review")
        self.votes("4", "拒绝", "原话")
        self.meetings.append(dict(id="new", date=WEEK, resolutions=[resolution("4", "待定", note="补充证据")]))
        rows = self.read(api.rows)["items"]
        self.assertEqual([r["topic_id"] for r in rows], ["2", "1", "3", "4"])
        self.assertTrue(all(r["status"] == "本周无更新" and not r["decision"] for r in rows[:3]))
        manual, = self.read(api.rows, status="可起草")["items"]
        self.assertEqual((manual["source"], manual["decision"], manual["outcome"], manual["majority"]),
                         ("manual", "待定", "待定", "拒绝"))
        self.assertEqual(manual["suggested_template"], "立项 · 待补材料")
        self.assertEqual(self.read(api.decisions, "4", WEEK), [manual])
        self.assertNotIn("opinions", manual)
        detail = self.read(api.detail, manual["row_id"])
        self.assertEqual([o["note"] for o in detail["opinions"]], ["原话", "原话"])
        counts, = self.read(api.weeks)["items"]
        self.assertEqual((counts["week"], counts["total"], counts["selectable"]), (WEEK, 4, 1))

    def test_vote_majority_is_not_a_grant_and_memo_is_not_a_public_note(self):
        self.sync("1", "pending")
        self.votes("1", "通过", "500 美元\n仅供内部\n秘密想法")
        before, = self.read(api.rows)["items"]
        self.assertEqual((before["status"], before["majority"]), ("待核对", "通过"))
        self.assertFalse(before["outcome"] or before["budget"] or before["suggested_template"])
        self.assertEqual(self.read(api.weeks)["items"][0]["recheck"], 1)
        with self.store.transaction() as db:
            raw, _ = api.lookup(db, before["row_id"])
            minutes_edit.save(db, WEEK, raw, dict(project="保密代号", note="不公开", budget="987"))
        memo = self.read(api.detail, before["row_id"])
        self.assertNotEqual(memo["version"], before["version"])
        self.assertEqual((memo["project"], memo["budget"], memo["note"]), ("Topic 1", "", ""))
        self.assertNotRegex(json.dumps(memo, ensure_ascii=False), r"保密代号|不公开|秘密想法|memo")
        self.confirm("1", decision="有条件通过", note="仅调整预算", budget="400")
        after = self.read(api.detail, before["row_id"])
        self.assertEqual((after["status"], after["source"], after["decision"], after["budget"]),
                         ("可起草", "host", "有条件通过", "400"))
        self.assertEqual(after["suggested_template"], "立项 · 有条件通过")
        self.assertTrue(after["requires_grant_confirmation"])
        self.assertNotEqual(memo["version"], after["version"])

    def test_funding_review_and_draft_status(self):
        self.sync("1", "in_progress")
        self.votes("1", "通过")
        self.confirm("1", decision="通过评审 + 同意拨款", milestone_id="M2", budget="40%")
        row, = self.read(api.rows)["items"]
        self.assertEqual((row["milestone_id"], row["budget"], row["suggested_template"]),
                         ("M2", "40%", "里程碑 · 通过评审"))
        self.assertIn("跟进付款并核对交易", row["followups"])
        self.assertFalse(row["requires_grant_confirmation"])
        draft = self.store.save_review_draft("1", "One", "", "reply", "私有正文", reply_week=WEEK)
        row = self.read(api.detail, row["row_id"])
        self.assertEqual(row["drafts"][0]["id"], draft)
        self.assertEqual(row["status"], "已起草")
        self.assertFalse(row["suggested_template"] or row["selectable"])
        self.assertNotIn("私有正文", str(row))
        self.sync("2", "in_progress")
        self.votes("2", "拒绝")
        self.confirm("2", decision="未通过评审", reply_matter="funding", funding_action="defer", note="请补充记录")
        funding, = self.read(api.rows, topic_id="2")["items"]
        self.assertEqual((funding["decision_label"], funding["suggested_template"]), ("暂缓拨款", "拨款 · 暂缓"))

    def test_private_fields_redaction_and_truncation(self):
        note = "a" * 470 + " api_key=1234567890xyz " + "b" * 30 + "\n内部备注：私密信息"
        self.meetings.append(dict(id="doc", date=WEEK, transcript="录音", resolutions=[
            resolution("18", "待定", note=note, talk_url="https://example.org/private")]))
        row, = self.read(api.rows)["items"]
        full = self.read(api.detail, row["row_id"])
        self.assertLess(len(row["note"]), len(full["note"]))
        self.assertIn("[已隐藏]", full["note"])
        self.assertNotRegex(str([row, full]), r"123456|私密信息|录音|private|https://")
        for marker in ("- 内部备注", "【仅内部】", "> Internal only", "[[minutes]]"):
            self.assertEqual(api._public("第一点\n- 第二点\n" + marker + " 私密信息", 150), "第一点\n- 第二点")

    def test_prior_publication_is_not_reactivated_by_the_supplement_or_memo(self):
        self.sync("1", "pending", OLD)
        self.votes("1", "拒绝", "此前评审", OLD)
        url = "https://talk.nervos.org/t/1"
        draft = self.store.save_review_draft("1", "One", url, "reply", "draft", reply_week=OLD)
        doc = self.store.mark_review_draft(draft, HOST)
        self.sync("1", "pending")
        carried, = self.read(api.rows)["items"]
        self.assertEqual((carried["source"], carried["origin_week"]), ("carried", OLD))
        self.assertEqual(self.read(api.detail, carried["row_id"])["opinions"][0]["origin_week"], OLD)
        self.meetings.append(dict(id="extra", date=WEEK, supplement_week=WEEK,
                                  resolutions=[resolution("1", "拒绝", round="1", note="上周补录")]))
        self.store.set_draft_publication(draft, doc["revision"], HOST, dict(
            id=900, post_number=9, url=url + "/9", created_at="2026-12-09T01:00:00Z"))
        current, = self.read(api.rows)["items"]
        self.assertEqual(current["status"], "需重新评审")
        self.assertFalse(current["decision"] or current["selectable"] or current["opinion_count"])
        old, = self.read(api.rows, status="此前已发布")["items"]
        self.assertNotEqual(old["row_id"], current["row_id"])
        self.assertEqual(old["prior_publication"], dict(reply_week=OLD, floor=9))
        self.assertEqual(self.read(api.decisions, "1", WEEK), [current])
        self.assertEqual(self.read(api.weeks)["items"][0]["appendix"], 1)
        posted, = self.read(api.rows, OLD)["items"]
        self.assertEqual(posted["status"], "已发布")
        self.assertEqual(posted["drafts"][0]["floor"], 9)
        self.assertFalse(self.read(api.check, WEEK)["items"])
        check = self.read(api.check, OLD)
        self.assertFalse(check["items"])
        self.assertEqual(check["counts"]["published"], 1)

    def test_applicant_update_needs_a_response_but_is_not_a_verdict(self):
        self.classified.update(in_progress=[dict(id=1, title="One")])
        with self.store.transaction() as db:
            weekly_roster.capture(db, WEEK, refreshed=dict(
                items={"in_progress": [dict(post_id=1, latest_op_floor=7)]}))
        before, = self.read(api.rows)["items"]
        self.assertEqual(before["status"], "待定论 · 需回复")
        self.assertTrue(before["needs_reply"] and before["confirmable"])
        self.assertFalse(before["selectable"] or before["decision"] or before["suggested_template"])
        self.assertEqual(self.read(api.weeks)["items"][0]["needs_reply"], 1)
        self.assertFalse(self.store.query("SELECT * FROM agenda_rounds"))
        self.assertFalse(self.store.query("SELECT * FROM review_drafts"))

    def test_final_round_is_not_lost_behind_a_full_page_of_old_imports(self):
        resolutions = [resolution("9", "待定", round=str(i)) for i in range(1, 12)]
        self.meetings.append(dict(id="manual", date=WEEK, resolutions=resolutions))
        self.assertTrue(all(r["past_round"] for r in self.read(api.rows)["items"]))
        active, = self.read(api.decisions, "9", WEEK)
        self.assertEqual(active["round"], "11")
        self.assertFalse(active["past_round"])

    def test_past_round_opinions_and_legacy_evidence(self):
        self.sync("1", "pending")
        self.votes("1", "拒绝", "第一轮")
        self.sync("1", "pending", floor=7)
        self.votes("1", "待定", "第二轮")
        old, = self.read(api.rows, status="历史轮次")["items"]
        active, = self.read(api.decisions, "1", WEEK)
        self.assertEqual(self.read(api.detail, old["row_id"])["opinions"][0]["note"], "第一轮")
        self.assertEqual(self.read(api.detail, active["row_id"])["opinions"][0]["note"], "第二轮")
        self.assertEqual((active["source"], active["outcome"]), ("async", "待定"))
        with self.store.transaction() as db:
            record = dict(topic_id="2", title="Earlier", report_period="", report_version=WEEK)
            db.execute("INSERT INTO meta VALUES(?,?)", (PRE_REVIEW_META_PREFIX+"2", json.dumps(record)))
        self.store.save_meeting_opinion("2", WEEK, A, "通过", "原始记录")
        legacy_item, = self.read(api.rows, topic_id="2")["items"]
        self.assertEqual((legacy_item["phase"], legacy_item["project"]), ("pre_review", "Earlier"))

    def test_check_filters_before_paging_and_counts_once_per_actionable_row(self):
        self.classified.update(in_progress=[dict(id=1, title="One")])
        self.meetings.append(dict(id="manual", date=WEEK, resolutions=[
            resolution("2", "暂无沟通", weekly_phase="pending"),
            resolution("3", "待定", weekly_phase="pending", note="请补充开发说明"),
            *[resolution("", "拒绝") for _ in range(10)]]))
        first = self.read(api.check)
        last = self.read(api.check, WEEK, first["next_offset"])
        self.assertEqual((first["total"], first["next_offset"], last["next_offset"]), (11, 10, None))
        self.assertEqual(first["counts"], last["counts"])
        items = first["items"] + last["items"]
        self.assertEqual(len(set(r["row_id"] for r in items)), 11)
        self.assertEqual([first["counts"][k] for k in
                          ("total", "ready", "quiet", "no_reply", "missing_link", "followups", "actionable")],
                         [13, 1, 1, 1, 10, 1, 11])
        self.assertEqual([r["topic_id"] for r in items if r["topic_id"]], ["3"])
        self.assertIn("跟踪申请人补充材料", items[0]["followups"])
        with self.assertRaises(ValueError):
            self.read(api.check, WEEK, -1)

    def test_check_preserves_missing_verdict_and_never_exposes_memos(self):
        self.sync("1", "pending")
        self.votes("1", "通过", "建议 500 美元")
        self.sync("2", "in_progress")
        self.store.save_meeting_opinion("2", WEEK, A, "", "申请人已回复")
        pending, = self.read(api.rows, topic_id="1")["items"]
        with self.store.transaction() as db:
            raw, _ = api.lookup(db, pending["row_id"])
            minutes_edit.save(db, WEEK, raw, dict(project="秘密名称", note="内部说明"))
        result = self.read(api.check)
        self.assertEqual([result["counts"][k] for k in ("missing_decision", "needs_reply", "recheck")], [2, 1, 1])
        self.assertTrue(all(not r["decision"] and not r["budget"] for r in result["items"]))
        self.assertNotRegex(str(result), "秘密名称|内部说明|500 美元|memo")
        self.assertIn("needs_reply", result["items"][0]["flags"])

    def test_check_collapses_draft_issues_and_omits_prior_or_published_rounds(self):
        self.sync("1", "pending")
        self.votes("1", "拒绝", "第一轮")
        self.sync("1", "pending", floor=7)
        self.votes("1", "待定", "第二轮")
        source = resolution("1", "待定", round="2")
        self.meetings.append(dict(id="original", date=WEEK, resolutions=[source]))
        draft = self.store.save_review_draft("1", "One", "", "reply", "Draft", reply_week=WEEK,
                    basis=dict(meeting_id="original", resolution_index=0, resolution=source))
        self.assertFalse(self.read(api.check)["items"])
        self.meetings[0]["resolutions"][0]["note"] = "说明变化"
        initial = self.store.review_document(draft)
        doc = self.store.edit_review_draft(draft, initial["revision"], "Revision")
        self.store.comment_on_review_draft(draft, doc["revision"], 0, 3, "批注原话", A)
        result = self.read(api.check)
        item, = result["items"]
        self.assertEqual(item["round"], "2")
        self.assertEqual(result["counts"]["stale_drafts"], 1)
        issue, = item["stale_drafts"]
        self.assertTrue(issue["modified"])
        self.assertEqual((issue["id"], issue["unresolved"]), (draft, 1))
        self.assertIn("会议决议已变化", issue["reasons"])
        self.assertNotIn("批注原话", str(item))
        self.assertIn("stale_drafts", item["flags"])
