"""Local HTTP and shared-room tests. Four distinct sessions, public Talk recordings."""
import unittest
import test_lifecycle_replay as replay
import test_live_meeting as live
from spark_web import review_focus

BASE = "/api/meeting-items/focus?topic_id=11308&week=2026-12-23"
HOST, A, B, C = replay.HOST, replay.A, replay.B, replay.C


class SharedFocus(unittest.TestCase):
    def setUp(self):
        run = replay.LifecycleReplay()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.f, self.m = run.f, run.m

    def test_independent_sessions_share_evidence_but_not_vote_rights(self):
        self.f.call(HOST, replay.cell.REFRESH, replay.cell.SUBJECT)
        with self.f.store.read_snapshot() as conn:
            before = list(conn.iterdump())
        views = [self.f.call(name, BASE + "&floor=23") for name in (HOST, A, B, C)]
        self.assertEqual([v["can_vote"] for v in views], [False, True, True, True])
        self.assertEqual(len({v["version"] for v in views}), 1)
        self.assertEqual(views[0]["material_version"], self.f.view(C)["materials"]["version"])
        for v in views:
            self.assertEqual((v["scene"], v["basis_floor"], v["floor"], v["floor_verified"]),
                             ("final", 23, 23, True))
            self.assertEqual(v["url"], "https://talk.nervos.org/t/11308/23")
            for key in ("items", "votes", "token", "csrf_token", "draft", "opinions"):
                self.assertNotIn(key, v)
        other = self.f.call(B, BASE + "&floor=20")
        self.assertEqual((other["basis_floor"], other["floor"]), (23, 20))
        self.assertNotEqual(other["version"], views[0]["version"])
        with self.f.store.read_snapshot() as conn:
            self.assertEqual(before, list(conn.iterdump()))

    def test_replacement_on_same_floor_invalidates_read_version(self):
        self.f.call(HOST, replay.cell.REFRESH, replay.cell.SUBJECT)
        view = self.f.call(A, BASE + "&floor=23")
        self.f.when = "2026-12-29T08:00:00+00:00"
        post = self.f.topic["post_stream"]["posts"][-1]
        post["cooked"] += "<p>模拟补充 M4 验收证明。</p>"
        post["updated_at"] = self.f.when
        self.m.act(B, "discover", self.m.view(B)["matters"])
        self.f.call(A, BASE + "&floor=23&version=" + view["version"], code=409)
        current = self.f.call(C, BASE + "&floor=23")
        self.assertNotEqual(current["version"], view["version"])
        self.assertEqual(current["updated_at"], self.f.when)

    def test_payment_location_is_not_delivery_or_cross_topic(self):
        self.m.load_tranfr()
        path = BASE.replace("11308", "10644")
        v = self.f.call(B, path + "&subject=30%2Fpayment")
        self.assertEqual((v["floor"], v["subject"]), (30, "30/payment"))
        self.f.call(B, path + "&subject=30/payment&floor=25", code=400)
        self.f.call(B, BASE + "&subject=30/payment", code=400)
        self.assertTrue(self.f.call(A, path + "&floor=50")["pause_reason"])

    def test_invalid_or_unprivileged_requests_have_no_cursor(self):
        for query in ("&topic_id=10644", "&week=2026-12-16", "&floor=0", "&floor=-1", "&floor=01",
                      "&subject=", "&member=hanssen", "&version=0", "&floor=20&floor=23"):
            self.f.call(A, BASE + query, code=400)
        self.f.call(A, BASE.replace("11308", "9999999"), code=404)
        self.f.call(A, BASE, data={"topic_id": "10644"}, code=405)
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE users SET role='viewer' WHERE forum_username=?", (A,))
        self.f.call(A, BASE, code=403)
        self.assertEqual(self.f.app.call(BASE, authenticated=False)[0], 401)

    def test_only_joined_clients_use_host_target(self):
        room = live.HostedMeeting()
        self.addCleanup(room.doCleanups)
        room.setUp()
        current = room.start('103', '104')
        def read():
            with room.store.read_snapshot() as conn:
                return review_focus.locate(conn, "102", live.WEEK, member=A, floor=5)
        initial = read()
        self.assertEqual(initial["meeting"]["topic_id"], "103")
        self.assertEqual(initial["meeting"]["host"], HOST)
        self.assertEqual(initial["topic_id"], "102")
        self.assertEqual(room.view()["token"], current["token"])
        room.send(current, "skip")
        later = read()
        self.assertEqual(later["meeting"]["topic_id"], "104")
        self.assertEqual(initial["version"], later["version"])
        self.assertNotIn("session_id", later["meeting"])
