"""Local HTTP replay of CellCat and Tranfr. Ballots and edits are simulated."""
import json
import unittest
from unittest.mock import patch

import review_read_replay as replay
from spark_web import forum_intake, mcp_history, review_calendar, review_materials

HOST, A, B, C = replay.HOST, replay.A, replay.B, replay.C
URL = "/api/meeting-items/thread?topic_id=11308"
BASE = URL + "&week=2026-12-23"


class ReadThread(unittest.TestCase):
    def setUp(self):
        run = replay.ReadReplay()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.f, self.m = run.f, run.m

    def capture(self, hour):
        self.f.when = f"2026-12-29T{hour:02}:00:00+00:00"
        forum_intake.capture(self.f.store, {"id": 11308}, self.f.topic, self.f.when)

    def snapshot(self):
        with self.f.store.read_snapshot() as db:
            return list(db.iterdump()), self.f.fetch.call_count

    def test_four_members_page_complete_text_without_writes_or_fetches(self):
        self.f.call(HOST, replay.cell.REFRESH, replay.cell.SUBJECT)
        self.enterContext(patch.object(review_calendar, "finish", side_effect=AssertionError("write on read")))
        before = self.snapshot()
        for who in (HOST, A, B, C):
            first = self.f.call(who, BASE + "&limit=20")
            self.assertEqual(first["source"], "forum_intake")
            self.assertEqual(first["next_after"], 20)
            last = self.f.call(who, BASE + "&after=20&snapshot=" + first["snapshot"])
            self.assertIsNone(last["next_after"])
            rows = first["posts"] + last["posts"]
            self.assertEqual([p["floor"] for p in rows], list(range(1, 24)))
            self.assertEqual(rows[21]["role"], "committee")
            post = rows[22]
            self.assertEqual((post["role"], post["username"], post["post_id"]),
                             ("applicant", replay.cell.OWNER, 28799))
            self.assertIn("结项验收", post["text"])
            self.assertTrue(post["created_at"] and post["updated_at"])
            self.assertTrue(post["link"].endswith("/11308/23"))
            self.assertFalse(first["personal"]["available"])
            self.assertNotIn("digest", post)
        self.assertEqual(before, self.snapshot())

    def test_versions_replay_and_per_member_differences(self):
        self.f.call(HOST, replay.cell.REFRESH, replay.cell.SUBJECT)
        self.f.vote(A, self.f.view(A), "通过并结项", "模拟原依据")
        original = self.f.call(A, BASE + "&floor=22")
        old, = original["posts"]
        self.capture(8)
        self.assertEqual(self.f.call(A, BASE + "&floor=22")["posts"][0]["revision"], old["revision"])
        changed = self.f.topic["post_stream"]["posts"][21]
        changed.update(updated_at="2026-12-29T09:00:00Z", cooked="模拟修订 developer@example.com")
        stream = self.f.topic["post_stream"]
        stream["posts"].append(dict(topic_id=11308, id=9000000, post_number=24, username="visitor",
                                     created_at="2026-12-29T09:00:00Z", cooked="模拟社区跟帖"))
        stream["stream"].append(9000000)
        self.capture(9)
        self.f.call(A, BASE + "&after=20&snapshot=" + original["snapshot"], code=409)
        self.f.vote(B, self.f.view(B), "待补充说明", "模拟新依据")
        result = self.f.call(A, BASE + "&floor=22")
        current, = result["posts"]
        self.assertNotIn("developer@example.com", str(result))
        self.assertEqual(len(current["revisions"]), 2)
        self.assertEqual(current["previous_revision"], old["revision"])
        prior = self.f.call(A, BASE + "&floor=22&revision=" + old["revision"])
        self.assertEqual(prior["posts"][0]["text"], old["text"])
        self.assertEqual(result["adopted"]["changed_floors"], [])
        self.assertEqual(result["personal"]["edited"], [22])
        self.assertEqual(result["personal"]["added"], [24])
        self.assertEqual(self.f.call(B, BASE)["personal"]["edited"], [])
        self.assertFalse(self.f.call(C, BASE)["personal"]["available"])
        self.assertFalse(self.f.call(HOST, BASE)["personal"]["available"])
        self.assertEqual(self.f.call(B, URL + "&floor=24")["posts"][0]["role"], "community")

    def test_restriction_blocks_current_and_old_versions_even_with_legacy_mcp(self):
        self.f.call(HOST, replay.cell.REFRESH, replay.cell.SUBJECT)
        old, = self.f.call(A, URL + "&floor=22")["posts"]
        self.f.topic["post_stream"]["posts"][21]["hidden"] = True
        self.capture(8)
        closed = self.f.call(A, URL + "&floor=22")
        self.assertFalse(closed["complete"])
        self.assertTrue(closed["posts"][0]["restricted"])
        self.assertNotIn("text", closed["posts"][0])
        self.assertNotIn(old["revision"], str(closed))
        self.f.call(A, URL + "&floor=22&revision=" + old["revision"], code=404)
        self.f.call(A, URL + "&floor=23&revision=" + old["revision"], code=404)

    def test_newer_mcp_snapshot_hides_newly_missing_and_previously_restricted_posts(self):
        self.f.topic["post_stream"]["posts"][19]["hidden"] = True
        self.capture(8)
        old, = self.f.call(A, URL + "&floor=22")["posts"]
        posts = [dict(floor=f, at="2026-12-29T08:00:00Z", role="applicant", text="模拟新材料")
                 for f in (1, 20, 23)]
        with self.f.store.transaction() as db:
            mcp_history.persist_topic(db, "11308", "2026-12-29T09:00:00Z", posts)
        latest = self.f.call(A, URL + "&limit=30")
        self.assertEqual(latest["source"], "agenda")
        self.assertFalse(latest["complete"])
        self.assertEqual(latest["posts"][-1]["text"], "模拟新材料")
        self.assertNotIn(old["text"], str(latest))
        for floor in (20, 22):
            self.assertTrue(latest["posts"][floor-1]["restricted"])
            self.assertNotIn("text", latest["posts"][floor-1])
        self.f.call(A, URL + "&floor=22&revision=" + old["revision"], code=404)

    def test_payment_is_not_the_delivery_baseline(self):
        self.m.load_tranfr()
        url = BASE.replace("11308", "10644")
        payment = replay.matters.subject(self.m.view(A), "payment", 30)
        self.m.ballot(A, payment, "同意拨款", "模拟意见")
        self.assertTrue(self.f.call(A, url + "&subject=30/payment")["personal"]["available"])
        self.assertFalse(self.f.call(A, url)["personal"]["available"])
        self.assertFalse(self.f.call(B, url + "&subject=30/payment")["personal"]["available"])
        self.f.call(A, url + "&subject=30/extension", code=400)

    def test_unadopted_evidence_cache_failure_and_no_history(self):
        cache = self.f.call(A, BASE)
        self.assertEqual(cache["source"], "agenda")
        self.assertIsNone(cache["posts"][0]["post_id"])
        self.assertFalse(cache["personal"]["available"])
        self.capture(8)
        result = self.f.call(A, BASE)
        self.assertEqual((result["adopted"]["basis_floor"], result["adopted"]["latest_floor"]), (20, 23))
        self.assertIn(23, result["adopted"]["changed_floors"])
        review_materials.record_failure(self.f.store, "11308", self.f.when, "internal failure details")
        failed = self.f.call(A, BASE)
        self.assertTrue(failed["stale"])
        self.assertFalse(failed["complete"])
        self.assertNotIn("internal failure details", str(failed))
        with self.f.store.transaction() as db:
            db.execute("DELETE FROM meta WHERE key IN ('forum_intake:11308','mcp_thread:11308','mcp_board')")
        empty = self.f.call(A, URL)
        self.assertFalse(empty["available"] or empty["complete"])

    def test_wrong_topic_or_corrupt_archive_is_not_projected(self):
        self.capture(8)
        with self.f.store.transaction() as db:
            raw = forum_intake.read(db, "11308")
            raw["posts"]["1"]["text"] = "wrong body"
            review_calendar.put(db, "forum_intake:11308", raw)
        denied = self.f.call(A, URL, code=400)
        self.assertNotIn("wrong body", json.dumps(denied))

    def test_inputs_read_only_and_role_bound(self):
        for extra in ("&user=zz", "&topic_id=10644", "&week=2026-12-23", "&limit=00", "&limit=51",
                      "&floor=-1", "&after=20", "&snapshot=X", "&floor=1&limit=5", "&revision=" + "a" * 64):
            self.f.call(A, BASE + extra, code=400)
        self.f.call(A, URL.replace("11308", "99999999"), code=404)
        self.f.call(A, BASE, data={}, code=405)
        with self.f.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE forum_username=?", (A,))
        self.f.call(A, BASE, code=403)
        self.assertEqual(self.f.app.call(BASE, authenticated=False)[0], 401)

    def test_pilot_read_contract_never_silently_discards_a_citation(self):
        self.capture(8)
        prior = self.snapshot()
        for member in (HOST, A, B, C):
            page = self.f.call(member, BASE)
            self.assertIn("evidence", page)
            self.assertEqual(page["reference_capabilities"]["schema"], "spark.review.references.v1")
            self.f.call(member, BASE + "&reference_revision=" + "a" * 64, code=404)
            for path in (replay.cell.OPINIONS, "/api/meeting-items/matters"):
                for field in ("references", "reference_context", "reference_confirmations"):
                    self.f.call(member, path, dict(topic_id="11308", week="2026-12-23",
                                note="不可丢弃引用", **{field: []}), code=400)
        self.assertEqual(prior, self.snapshot())
