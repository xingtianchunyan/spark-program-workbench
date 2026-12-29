"""Manual decisions use the liaison session, never the request's claimed member."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from spark_web import execution_funds, server, storage
import test_unified_minutes_api as http

NEW = "/api/meetings"
EDIT = "/api/weekly-minutes/edit"
BULK = "/api/legacy/section"
TOPIC = "303"


class MinutesAuthority(unittest.TestCase):
    def setUp(self):
        f = self.f = http.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.save = self.enterContext(patch.object(server.legacy, "save_data", side_effect=f.app.data.update))
        self.approval = dict(project="Demo", decision="通过", budget="100", round="1",
                             main_post_url="https://talk.nervos.org/t/303", note="已核对")
        self.doc = dict(date=http.WEEK, title="测试会议", resolutions=[self.approval])
        f.vote(TOPIC, "通过", members=(http.A,))

    def login(self, name, role="operator"):
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE users SET forum_username=?,role=? WHERE username='operator'", (name, role))

    def test_one_vote_cannot_become_formal_by_any_member_or_configuration_admin(self):
        f = self.f
        before = deepcopy(f.app.data)
        rows = f.rows()
        revision = storage.checksum(f.manual)
        old = NEW + "/m1"
        action = dict(self.doc, revision=revision, can_confirm_week=True, forum_username=http.HOST)
        bulk = dict(section="meetings", value=[action], revision=storage.checksum(before["meetings"]))
        with patch.object(server.legacy, "fetch_talk_attachment") as fetch:
            for member, role in [(http.A, "operator"), (http.B, "approver"), (http.C, "administrator"),
                                 (http.HOST, "viewer")]:
                self.login(member, role)
                for path, data in [(NEW, action), (old+"/update", action), (BULK, bulk),
                                   (old+"/link-talk", action), (old+"/refresh-posts", action),
                                   (EDIT, dict(f.ref(rows["101"]), week=http.WEEK, decision="通过", budget="100")),
                                   (EDIT, dict(f.ref(rows[TOPIC]), week=http.WEEK, **self.approval))]:
                    with self.subTest(member=member, path=path):
                        self.assertEqual(f.call(path, data)[0], 403)
                with self.assertRaises(PermissionError):
                    server._write_meeting(dict(forum_username=member, role=role, username=member),
                                          dict(revision=revision), "m1", delete=True)
            fetch.assert_not_called()
        self.save.assert_not_called()
        self.login(http.HOST)
        self.assertEqual(f.app.data, before)
        self.assertEqual(rows[TOPIC], f.rows()[TOPIC])
        with f.store.read_snapshot() as conn:
            self.assertFalse(execution_funds.confirmed_records(conn, TOPIC, f.app.data["meetings"]))

    def test_one_vote_needs_explicit_offline_proof_and_keeps_it_out_of_minutes(self):
        f = self.f
        before = f.store.meeting_opinions(TOPIC, http.WEEK)
        code, reply = f.call(NEW, self.doc)
        self.assertEqual(code, 409, reply)
        proof = dict(fingerprint=reply["minutes_confirmation"]["fingerprint"], held_on="2026-12-15",
                     participants=[http.B, http.C], source="线下会议记录", reason="已核对两位委员的结论和金额")
        for change in (dict(participants=[http.A]*2), dict(participants=[http.B, http.C, http.C]),
                       dict(held_on="2999-01-01"), dict(participants=[http.HOST, http.A]),
                       dict(reason=" "), dict(source=""), dict(held_on="未知")):
            self.assertEqual(f.call(NEW, dict(self.doc, minutes_confirmation=dict(proof, **change)))[0], 400)
        data = dict(self.doc, minutes_confirmation=proof)
        changed = dict(data, resolutions=[dict(self.approval, budget="200")])
        self.assertEqual(f.call(NEW, changed)[0], 409)
        self.save.assert_not_called()
        code, saved = f.call(NEW, data)
        self.assertEqual(code, 200, saved)
        self.assertEqual(f.store.meeting_opinions(TOPIC, http.WEEK), before)
        self.assertNotIn(proof["reason"], str(f.app.data))
        audit = f.store.query("SELECT * FROM audit_events WHERE action='meeting_created'")
        self.assertEqual(len(audit), 1)
        evidence = json.loads(audit[0]["details_json"])["offline_confirmation"]
        self.assertEqual(set(evidence["participants"]), {http.B, http.C})
        self.assertEqual(evidence["items"][0]["budget"], "100")
        self.assertEqual(evidence["reason"], proof["reason"])
        self.assertEqual(f.rows()[TOPIC]["source"], "manual")
        # An unrelated update to the original title needs no retroactive attestation.
        self.assertEqual(f.call(NEW+"/"+saved["id"]+"/update",
                               dict(revision=storage.checksum(saved), title="修正标题"))[0], 200)

    def test_effective_majority_matches_week_round_and_topic_only(self):
        f = self.f
        f.vote(TOPIC, "通过", members=(http.B,))
        for change in (dict(round="2"), dict(main_post_url="https://talk.nervos.org/t/404")):
            res = f.call(NEW, dict(self.doc, resolutions=[dict(self.approval, **change)]))
            self.assertEqual(res[0], 409, res)
        self.assertEqual(f.call(NEW, dict(self.doc, date="2026-12-16"))[0], 409)
        self.save.assert_not_called()
        self.assertEqual(f.call(NEW, self.doc)[0], 200)
        self.assertEqual(f.rows()[TOPIC]["budget"], "100")

    def test_majority_against_approval_does_not_satisfy_manual_approval(self):
        self.f.vote(TOPIC, "拒绝", members=(http.B, http.C))
        code, reply = self.f.call(NEW, self.doc)
        self.assertEqual(code, 409, reply)
        self.assertEqual(reply["minutes_confirmation"]["items"][0]["topic"], TOPIC)
        self.save.assert_not_called()

    def test_supplement_and_relink_need_their_own_evidence(self):
        f = self.f
        row = f.rows()[TOPIC]
        status, reply = f.call(EDIT, dict(f.ref(row), week=http.WEEK, decision="通过", budget="100"))
        self.assertEqual(status, 409, reply)
        f.manual["resolutions"].append(dict(self.approval, main_post_url=""))
        with patch.object(server.legacy, "find_post_by_project_name", return_value=self.approval["main_post_url"]):
            status, reply = f.call(NEW+"/m1/refresh-posts", dict(revision=storage.checksum(f.manual)))
            self.assertEqual(status, 409, reply)
        self.save.assert_not_called()
