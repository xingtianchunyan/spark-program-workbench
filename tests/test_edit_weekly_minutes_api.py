"""Exercise individual minutes edits through the real handler with disposable storage."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_unified_minutes_api as api


EDIT = "/api/weekly-minutes/edit"


class EditWeeklyMinutesApi(unittest.TestCase):
    def setUp(self):
        f = self.f = api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.save = self.enterContext(patch.object(
            api.server.legacy, "save_data", side_effect=lambda data: f.app.data.update(deepcopy(data))))

    @staticmethod
    def payload(row, **edits):
        fields = {name: row.get(name, "") for name in (
            "key", "revision", "project", "decision", "round", "budget", "note", "main_post_url", "talk_url")}
        return dict(fields, week=api.WEEK, **edits)

    def edit(self, row, **edits):
        code, reply = self.f.call(EDIT, self.payload(row, **edits))
        self.assertEqual(code, 200, reply)

    def test_imported_resolution_updates_in_place_and_keeps_other_material(self):
        f = self.f
        f.manual.update(transcript="原录音文字", ai_summary="原摘要", meet_link="会议信息")
        f.manual["resolutions"][0].update(talk_url="https://talk.nervos.org/t/alpha/101/2",
                                         talk_file="saved.txt", custom={"reference": 5})
        old = deepcopy(f.manual)
        row = f.rows()["101"]
        self.assertEqual(row["talk_url"], old["resolutions"][0]["talk_url"])
        self.edit(row, project="Alpha SDK", round="R1", note="第一行\n第二行")
        updated, = f.app.data["meetings"]
        old["resolutions"][0].update(project="Alpha SDK", note="第一行\n第二行")
        self.assertEqual(updated, old)
        current = f.rows()["101"]
        self.assertEqual(current["note"], "第一行\n第二行")
        self.assertNotEqual(row["revision"], current["revision"])
        self.assertEqual(f.call(EDIT, self.payload(row, note="过期编辑"))[0], 409)
        self.assertEqual(f.app.data["meetings"], [old])
        self.edit(current, talk_url="https://talk.nervos.org/t/alpha/101/3")
        self.assertFalse(f.app.data["meetings"][0]["resolutions"][0].get("talk_file"))

    def test_unlinked_import_can_be_linked_without_matching_other_rows_by_name(self):
        f = self.f
        f.manual["resolutions"].append(dict(project="Beta", decision="待定", note="未关联的另一项"))
        old = deepcopy(f.manual["resolutions"][:2])
        row = f.rows()[""]
        self.assertFalse(row["selectable"])
        self.edit(row, main_post_url="https://talk.nervos.org/t/505/9")
        rows = f.rows()
        self.assertNotIn("", rows)
        self.assertEqual(rows["505"]["note"], "未关联的另一项")
        self.assertEqual(f.app.data["meetings"][0]["resolutions"][:2], old)
        self.assertEqual(f.call(EDIT, self.payload(row, main_post_url="https://talk.nervos.org/t/606"))[0], 409)

    def test_csrf_and_viewer_permissions_apply_to_both_sources(self):
        f = self.f
        f.vote("303", members=(api.A,))
        rows = f.rows()
        payloads = [self.payload(rows[topic], note="无权限写入") for topic in ("101", "303")]
        for payload in payloads:
            self.assertEqual(f.call(EDIT, payload, csrf=False)[0], 403)
        with f.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE username='operator'")
        for payload in payloads:
            self.assertEqual(f.call(EDIT, payload)[0], 403)
        self.assertEqual(f.rows(), rows)
        self.save.assert_not_called()

    def test_member_cannot_override_manual_or_automatic_rows(self):
        f = self.f
        f.vote("303")
        rows = f.rows()
        with f.store.transaction() as db:
            db.execute("UPDATE users SET forum_username=? WHERE username='operator'", (api.A,))
        self.assertEqual(f.call(EDIT, self.payload(rows["303"], note="不可覆盖自动汇总"))[0], 403)
        self.assertEqual(f.call(EDIT, self.payload(rows["202"], note="更正手动决议"))[0], 403)
        self.save.assert_not_called()
        after = f.rows()
        self.assertEqual(after["202"], rows["202"])
        self.assertEqual(after["303"], rows["303"])

    def test_automatic_row_rejects_reassignment_and_invalid_amounts(self):
        f = self.f
        f.vote("303")
        row = f.rows()["303"]
        for changes in (dict(main_post_url="https://talk.nervos.org/t/404"), dict(round="2"),
                        dict(talk_url="https://example.org/t/303"), dict(decision="通过", budget="0"),
                        dict(decision="有条件通过", budget="待核对"), dict(project=" ")):
            with self.subTest(**changes):
                self.assertEqual(f.call(EDIT, self.payload(row, **changes))[0], 400)
        self.assertEqual(f.rows()["303"], row)
        self.save.assert_not_called()

    def test_edit_single_automatic_resolution_retains_votes_and_snapshot(self):
        f = self.f
        f.vote("303")
        f.vote("404")
        rows = f.rows()
        old = deepcopy(f.manual)
        votes = f.store.meeting_opinions("303", api.WEEK)
        snapshots = f.store.query("SELECT * FROM async_minutes ORDER BY id")
        self.edit(rows["303"], note="请补充测试网演示。")
        after = f.rows()
        self.assertEqual(after["303"]["key"], rows["303"]["key"])
        self.assertEqual((after["303"]["source"], after["303"]["note"]), ("manual", "请补充测试网演示。"))
        self.assertTrue(after["303"]["selectable"])
        self.assertEqual(after["404"], rows["404"])
        self.assertIn(old, f.app.data["meetings"])
        self.assertEqual(sum(len(m["resolutions"]) for m in f.app.data["meetings"]), 3)
        self.assertEqual(f.store.meeting_opinions("303", api.WEEK), votes)
        self.assertEqual(f.store.query("SELECT * FROM async_minutes ORDER BY id"), snapshots)
        self.assertEqual(f.call(api.PLAN, f.selection(rows["303"]))[0], 409)
        self.assertFalse(f.app.ai_calls)

    def test_undecided_note_is_not_a_vote_or_a_formal_resolution(self):
        f = self.f
        f.vote("303", members=(api.A,))
        row = f.rows()["303"]
        self.assertFalse(row["majority"])
        votes = f.store.meeting_opinions("303", api.WEEK)
        self.edit(row, decision="", note="待会后核实")
        current = f.rows()["303"]
        self.assertEqual(current["memo"], "待会后核实")
        self.assertFalse(current["selectable"] or current["decision"] or current["majority"])
        self.assertEqual(current["status"], row["status"])
        self.assertEqual(f.store.meeting_opinions("303", api.WEEK), votes)
        self.assertEqual(f.call(EDIT, self.payload(row, note="旧窗口保存"))[0], 409)
        self.assertFalse(current["meeting_id"])
        self.assertEqual(f.call(api.PLAN, dict(f.selection(current), meeting_id="m1"))[0], 409)
        f.vote("303", members=(api.B,))
        after = f.rows()["303"]
        self.assertEqual((after["source"], after["decision"]), ("async", "待定"))
        self.assertTrue(after["selectable"])
        self.assertEqual(after["memo"], "待会后核实")
        self.assertNotIn("待会后核实", after["note"])
        self.assertEqual(f.call(EDIT, self.payload(current, note="表决前的编辑"))[0], 409)

    def test_can_revise_a_working_note_after_a_decision_exists(self):
        f = self.f
        f.vote("303", members=(api.A,))
        self.edit(f.rows()["303"], note="请核对")
        f.vote("303", members=(api.B,))
        row = f.rows()["303"]
        self.assertEqual(row["source"], "async")
        self.edit(row, decision="", note="已核对", memo_only=True)
        updated = f.rows()["303"]
        self.assertEqual(updated["memo"], "已核对")
        self.assertEqual(updated["resolution_fingerprint"], row["resolution_fingerprint"])
        self.assertEqual(updated["selectable"], row["selectable"])
        self.edit(updated, decision="", note="", memo_only=True)
        self.assertNotIn("memo", f.rows()["303"])
        self.save.assert_not_called()

    def test_carried_note_belongs_only_to_this_week(self):
        f = self.f
        f.vote("303")
        prior = f.rows()["303"]
        following = "2026-12-16"
        with f.store.transaction() as db:
            api.agenda_rounds.sync(db, following, {"303": dict(bucket="pending", title="Project 303")},
                                   [], api.server.utcnow())

        def read_rows():
            code, data = f.call(api.RECORDS)
            self.assertEqual(code, 200, data)
            return {w["week"]: row for w in data["weeks"] for row in w["rows"] if row["topic_id"] == "303"}

        carried = read_rows()[following]
        self.assertEqual(carried["source"], "carried")
        payload = self.payload(carried, decision="", note="本周未重新讨论")
        self.assertEqual(f.call(EDIT, payload)[0], 409)
        code, reply = f.call(EDIT, dict(payload, week=following))
        self.assertEqual(code, 200, reply)
        rows = read_rows()
        self.assertEqual(rows[api.WEEK], prior)
        self.assertEqual(rows[following]["memo"], "本周未重新讨论")
        self.assertEqual(rows[following]["decision"], prior["decision"])
        self.assertFalse(rows[following]["selectable"])

    def test_live_meeting_accepts_notes_without_advancing_the_agenda(self):
        f = self.f
        api.live_meeting.action(f.store, api.HOST, api.WEEK, dict(action="start", topics=["404"]))
        f.vote("404")
        row = f.rows()["404"]
        self.assertEqual(row["status"], "会议中")
        self.assertEqual(f.call(EDIT, self.payload(row, decision="待定", note="提前确认"))[0], 409)
        self.edit(row, decision="", note="继续讨论")
        after = f.rows()["404"]
        self.assertEqual((after["status"], after["memo"]), ("会议中", "继续讨论"))
        self.assertFalse(after["selectable"])
        self.assertEqual(api.live_meeting.state(f.store, api.HOST, api.WEEK)["index"], 0)

    def test_edit_after_drafting_or_publication_cannot_change_body_or_generate_again(self):
        f = self.f
        f.vote("303")
        payload = f.plan(f.rows()["303"])
        code, result = f.call(api.DRAFT, payload)
        self.assertEqual(code, 200, result)
        for status in ("已起草", "已发布"):
            if status == "已发布":
                with f.store.transaction() as db:
                    db.execute("""UPDATE review_drafts SET published_post_id=99, published_floor=9,
                                  published_at='2026-12-13T10:00:00+00:00' WHERE id=?""", (result["draft_id"],))
            original = f.store.query("SELECT * FROM review_drafts")
            row = f.rows()["303"]
            self.assertEqual(row["status"], status)
            self.edit(row, note=status + "后的补充说明")
            after = f.rows()["303"]
            self.assertEqual(after["note"], status + "后的补充说明")
            self.assertEqual(after["status"], status)
            self.assertFalse(after["selectable"])
            self.assertEqual(f.call(api.PLAN, f.selection(after))[0], 409)
            self.assertEqual(f.call(api.DRAFT, payload)[0], 409)
            self.assertEqual(f.store.query("SELECT * FROM review_drafts"), original)
        self.assertEqual(len(f.app.ai_calls), 1)
