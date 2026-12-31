"""CellCat at the Wednesday boundary. Compare older evidence without adopting its votes."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_cellcat_replay as cell
from spark_web import agenda_rounds, forum_intake, legacy, mcp_history, meeting_agenda, review_calendar, review_materials, server
from spark_web.storage import ReviewConflict


NEXT = "2026-12-30"
TARGET = dict(topic_id=cell.TOPIC, week=NEXT)
QUERY = f"?topic_id={cell.TOPIC}&week={NEXT}"


class WeekMaterialBaseline(unittest.TestCase):
    def setUp(self):
        self.f = cell.CellCatReplay()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        # Match wallet-only roles on the isolated one-time-code accounts.
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE users SET role='operator' WHERE forum_username IN (?,?,?)",
                         (cell.ZZ, cell.HANS, cell.YIXIU))
        self.old_items = self.f.old_vote()["items"]
        self.card = legacy.load_cache()["classified"]["in_progress"][0]
        self.first = deepcopy(self.f.topic)
        self.first.update(posts_count=22, highest_post_number=22)
        self.first["post_stream"]["posts"].pop()
        self.first["post_stream"]["stream"].pop()
        self.f.when = "2026-12-29T15:59:59+00:00"

    def observe(self, topic):
        forum_intake.capture(self.f.store, self.card, topic, self.f.when)

    def midnight(self, *, initialize=True):
        self.f.when = "2026-12-29T16:00:00+00:00"
        if initialize:
            server._sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))

    def view(self, member):
        return self.f.call(member, cell.OPINIONS + QUERY)

    def assert_waiting(self, state):
        self.assertTrue(state["pending"])
        self.assertIn("待同步", state["reason"])
        self.assertNotIn("有变化", state["reason"])
        self.assertEqual(state["changed_floors"], [])
        self.assertFalse(state["basis_floor"])

    def test_midnight_without_new_posts_four_members_then_adopt_same_material(self):
        self.observe(self.first)
        self.assertFalse(self.f.view(cell.ZZ)["materials"]["pending"])
        self.midnight(initialize=False)
        agenda = server._current_agenda()
        self.assert_waiting(agenda["items"]["in_progress"][0]["materials"])
        for member in self.f.sessions:
            self.assert_waiting(self.view(member)["materials"])
        with self.f.store.read_snapshot() as conn:
            self.assertFalse(agenda_rounds.read(conn, cell.TOPIC, NEXT))
        self.midnight()
        for member in self.f.sessions:
            opened = self.view(member)
            self.assert_waiting(opened["materials"])
            self.assertFalse(opened["suspended"])
            self.assertEqual((opened["number"], opened["items"], opened["votes"]), (5, [], {}))
        focus = self.f.call(cell.HANS, "/api/meeting-items/focus" + QUERY)
        self.assertIn("待同步", focus["pause_reason"])
        self.assert_waiting(server._current_agenda()["items"]["in_progress"][0]["materials"])
        stale = self.view(cell.HANS)
        self.f.call(cell.HANS, cell.OPINIONS, dict(**TARGET, note="材料未同步", number=stale["number"],
                    material=stale["material"]), 409)
        self.f.when = "2026-12-29T16:10:00+00:00"
        self.f.fetch.return_value = self.first
        self.f.call(cell.HOST, cell.REFRESH, TARGET)
        for member in self.f.sessions:
            current = self.view(member)
            self.assertEqual((current["number"], current["floor"], current["votes"]), (5, 20, {}))
            self.assertFalse(current["materials"]["pending"])
            self.assertEqual(current["materials"]["changed_floors"], [])
            self.assertEqual(self.f.view(member)["items"], self.old_items)
        current = self.view(cell.HANS)
        saved = self.f.call(cell.HANS, cell.OPINIONS, dict(**TARGET, note="本期重新核实", decision="提醒更新",
                            number=current["number"], material=current["material"],
                            review_scene=current["execution"]["scene"]))
        self.assertEqual(saved["votes"], {"提醒更新": 1})
        self.assertFalse(self.f.store.query("SELECT * FROM sync_jobs"))

    def test_old_panel_cache_alone_does_not_turn_floor_20_into_an_edit(self):
        with self.f.store.read_snapshot() as conn:
            self.assertFalse(forum_intake.read(conn, cell.TOPIC))
        self.midnight()
        current = self.view(cell.HANS)
        self.assert_waiting(current["materials"])
        self.assertEqual(current["materials"]["latest_floor"], 20)
        self.assertFalse(current["suspended"])

    def test_genuine_new_request_only_signals_floor_23(self):
        self.observe(self.first)
        self.midnight()
        self.f.when = "2026-12-29T16:05:00+00:00"
        self.observe(self.f.topic)
        for member in self.f.sessions:
            current = self.view(member)
            self.assertEqual(current["materials"]["changed_floors"], [23])
            self.assertTrue(current["materials"]["pending"])
            self.assertFalse(current["materials"]["basis_floor"])
            self.assertEqual(current["items"], [])

    def test_an_old_floor_edit_is_a_change_even_if_the_last_floor_is_the_same(self):
        self.observe(self.first)
        self.midnight()
        self.f.when = "2026-12-29T16:05:00+00:00"
        self.first["post_stream"]["posts"][0]["cooked"] += "<p>模拟修改交付范围并提出延期。</p>"
        self.first["post_stream"]["posts"][0]["updated_at"] = self.f.when
        self.observe(self.first)
        state = self.view(cell.ZZ)["materials"]
        self.assertEqual((state["latest_floor"], state["changed_floors"]), (20, [1]))

    def test_missing_baseline_never_invents_changes_and_failure_remains_visible(self):
        with self.f.store.transaction() as conn:
            conn.execute("DELETE FROM agenda_rounds WHERE topic_id=?", (cell.TOPIC,))
        self.observe(self.f.topic)
        self.midnight()
        self.assert_waiting(self.view(cell.HOST)["materials"])
        review_materials.record_failure(self.f.store, cell.TOPIC, self.f.when, "模拟跟帖采集失败")
        failed = self.view(cell.ZZ)["materials"]
        self.assertIn("采集失败", failed["reason"])
        self.assertFalse(failed["complete"])
        self.assertEqual(failed["changed_floors"], [])

    def test_different_phase_is_not_a_reference_for_the_new_request(self):
        self.observe(self.f.topic)
        board = legacy.load_cache()["classified"]
        board["pending"] = board.pop("in_progress")
        self.midnight()
        opened = self.view(cell.HANS)
        self.assertEqual(opened["bucket"], "pending")
        self.assert_waiting(opened["materials"])

    def test_an_intervening_public_reply_breaks_the_comparison(self):
        draft = self.f.store.save_review_draft(cell.TOPIC, "CellCat", "", "", "模拟回复", reply_week=cell.WEEK)
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET published_post_id=28672, published_floor=22 WHERE id=?", (draft,))
        self.observe(self.f.topic)
        self.midnight()
        self.assert_waiting(self.view(cell.YIXIU)["materials"])

    def finish_batch_at(self, stamp):
        """Advance time after the project inspection, before publishing the shared roster."""
        inspect = review_materials._inspect
        self.f.fetch.return_value = self.first

        def inspect_then_tick(*args, **kwargs):
            result = inspect(*args, **kwargs)
            self.f.when = stamp
            return result

        with patch.object(review_materials, "_inspect", side_effect=inspect_then_tick):
            return review_materials.check_all(self.f.store, cell.WEEK, cell.HANS, fetch=self.f.fetch,
                                              clock=server.utcnow, on_ready=server._sync_agenda)

    def test_later_batch_time_cannot_downgrade_the_thread_to_a_preview(self):
        self.f.when = "2026-12-29T09:00:02+00:00"
        observed = self.f.when
        batch = self.finish_batch_at("2026-12-29T09:00:04+00:00")
        self.assertEqual(batch["checks"][cell.TOPIC]["outcome"], "updated")
        self.f.call(cell.HANS, "/api/meeting-items/continuity", {})
        with self.f.store.read_snapshot() as conn:
            archive = forum_intake.read(conn, cell.TOPIC)
            panel = review_calendar.get(conn, "panel_posts:" + cell.TOPIC)
            mcp = review_calendar.get(conn, mcp_history.KEY + cell.TOPIC)
            self.assertEqual((archive["observed_at"], panel["at"], mcp["as_of"]), (observed,) * 3)
            row = archive["posts"]["20"]
            self.assertEqual((row["post_id"], row["username"]), (28565, cell.OWNER))
            self.assertEqual(len(archive["posts"]), 22)
            meta, rows = mcp_history.load(conn, cell.TOPIC)
            self.assertTrue(meta["complete"])
            self.assertEqual(len(rows), 22)
            self.assertEqual(rows[20]["role"], "applicant")
            self.assertEqual(rows[20]["text"], row["text"])
        url = f"/api/meeting-items/thread?topic_id={cell.TOPIC}&week={cell.WEEK}&floor=20"
        for who in self.f.sessions:
            thread = self.f.call(who, url)
            row, = thread["posts"]
            self.assertEqual((thread["source"], row["post_id"], row["username"]),
                             ("forum_intake", 28565, cell.OWNER))
            self.assertEqual(self.f.view(who)["items"], self.old_items)

    def test_batch_cannot_publish_old_observations_into_the_next_week(self):
        with self.assertRaises(ReviewConflict):
            self.finish_batch_at("2026-12-29T16:00:00+00:00")
        stamp = legacy.meeting_items_get(refresh_if_empty=False).get("updated_at")
        self.assertFalse(stamp and meeting_agenda.week_start(stamp) == NEXT)
        with self.f.store.read_snapshot() as conn:
            self.assertFalse(agenda_rounds.read(conn, cell.TOPIC, NEXT))
            self.assertFalse(review_calendar.get(conn, "weekly_roster:" + NEXT))
        self.assertEqual(self.f.view(cell.HOST)["items"], self.old_items)
