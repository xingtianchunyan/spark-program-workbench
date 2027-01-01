"""CellCat #11308. Public evidence only. Identities, clocks and ballots are simulated.

For a full replay set SPARK_CELLCAT_TOPIC to a private copy of the merged
Discourse JSON windows /t/11308.json and /t/11308/23.json. No network fetch
is made by this module. CI uses just the relevant public excerpts.
"""
import http.cookiejar
import json
import os
from pathlib import Path
import unittest
import urllib.request
from unittest.mock import patch

import test_meeting_draft_api as api
from spark_web import access_codes, agenda_rounds, forum_intake, independent_scan, legacy, mcp_access, server, storage


HOST, ZZ, HANS, YIXIU = "xingtianchunyan", "zz_tovarishch", "hanssen", "yixiu.ckbfans.bit"
TOPIC, WEEK = "11308", "2026-12-23"
SUBJECT = dict(topic_id=TOPIC, week=WEEK)
OPINIONS = "/api/meeting-items/opinions"
REFRESH = "/api/meeting-items/refresh-topic"
OWNER = "cool007zqw"
NOTE = "模拟评审：已看到第 23 楼，请补充核对演示。"


def source_posts():
    path = os.getenv("SPARK_CELLCAT_TOPIC")
    if path:
        topic = json.loads(Path(path).read_text(encoding="utf-8"))
        posts = topic["post_stream"]["posts"]
        if (topic["id"] != int(TOPIC) or [p["post_number"] for p in posts] != list(range(1, 24))
                or [p["id"] for p in posts] != topic["post_stream"]["stream"]
                or any(p["topic_id"] != int(TOPIC) for p in posts)
                or posts[-1]["id"] != 28799 or "M4 结项验收" not in posts[-1]["cooked"]):
            raise ValueError("Expected the complete 2026-12-29 CellCat capture through floor 23")
        return posts
    rows = [
        (1, 27710, "2026-11-23T08:15:26.087Z", OWNER, "CellCat 是一个跑在 CKB 上的全链上基因猫小游戏"),
        (20, 28565, "2026-12-22T08:33:12.135Z", OWNER, "以下是 CellCat 本周进度更新（M3：CCC 多钱包接入与完整版上线）"),
        (22, 28672, "2026-12-24T12:27:04.911Z", HOST, "We’ve noticed that your updates have been very consistent."),
        (23, 28799, "2026-12-29T04:55:31.960Z", OWNER, "请委员会审阅并确认 M4 结项验收。"),
    ]
    # Preserve Discourse continuity while withholding unrelated bodies and contact data.
    ids = (27710, 27892, 27893, 27899, 27924, 27947, 27948, 27970, 28066, 28069, 28071, 28077,
           28195, 28198, 28201, 28234, 28235, 28237, 28318, 28565, 28566, 28672, 28799)
    posts = [dict(topic_id=int(TOPIC), post_number=n, id=i, hidden=True) for n, i in enumerate(ids, 1)]
    for n, i, at, user, text in rows:
        posts[n-1] = dict(topic_id=int(TOPIC), post_number=n, id=i, created_at=at, username=user, cooked=text)
    return posts


class CellCatReplay(unittest.TestCase):
    def setUp(self):
        self.app = api.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.app.data["meetings"] = []
        self.store = self.app.store
        self.enterContext(patch.object(server, "WALLET_ONLY_LOGIN", False))
        self.sessions = {}
        codes = access_codes.issue_batch("https://example.test", store=self.store,
                                         secret=server.SESSION_SECRET, root=Path(self.app.tmp.name))["codes"]
        for name in (HOST, ZZ, HANS, YIXIU):
            jar = http.cookiejar.CookieJar()
            client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            req = urllib.request.Request(self.app.base + "/api/login",
                                         data=json.dumps({"access_code": codes[name]}).encode(),
                                         headers={"Content-Type": "application/json"})
            with client.open(req, timeout=5) as response:
                csrf = json.load(response)["csrf_token"]
            token = next(c.value for c in jar if c.name == "spark_session")
            self.sessions[name] = dict(token=token, csrf=csrf)
        self.assertEqual(len({s["token"] for s in self.sessions.values()}), 4)
        self.assertEqual(len({s["csrf"] for s in self.sessions.values()}), 4)

        self.when = getattr(self, "start_at", "2026-12-29T04:45:48+00:00")
        with self.store.transaction() as conn:
            # Align the disposable sessions with the historical clock, independent of CI date.
            conn.execute("UPDATE sessions SET expires_at='2026-12-30T00:00:00+00:00'")
            agenda_rounds.write(conn, TOPIC, "2026-12-16", dict(number=3, bucket="in_progress", title="CellCat",
                                                            past=[], inherited=[], pre_week="", warning="", floor=19))
        for module in (server, storage):
            self.enterContext(patch.object(module, "utcnow", side_effect=lambda: self.when))
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server, "_current_forum_weekly", return_value=None))
        self.enterContext(patch.object(server, "_pre_review_decisions", return_value=[]))
        self.enterContext(patch.object(mcp_access, "enabled", return_value=True))
        self.enterContext(patch.object(server, "automation", side_effect=AssertionError("No external sync")))
        posts = source_posts()
        card = dict(id=int(TOPIC), title="CellCat", author=OWNER, posts_count=len(posts)-1,
                    highest_post_number=22, url="https://talk.nervos.org/t/11308")
        board = dict(classified=dict(in_progress=[card], spark_program={}))
        self.enterContext(patch.object(legacy, "load_cache", return_value=board))
        refreshed, snapshots, observations, history = legacy.collect_known_posts(
            board["classified"], lambda _: posts[:-1], self.when, {})
        updates = refreshed["applicant_updates"]
        self.enterContext(patch.multiple(legacy, _MEETING_ITEMS=refreshed, _APPLICANT_SNAPSHOT=snapshots,
                                         _TOPIC_SNAPSHOT=(updates, history), _EXECUTION_SNAPSHOT=(updates, observations)))
        self.topic = dict(id=int(TOPIC), posts_count=len(posts), highest_post_number=23,
                          post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))
        self.fetch = self.enterContext(patch.object(server, "fetch_topic", return_value=self.topic))
        server._sync_agenda(refreshed)
        for name in self.sessions:
            current = self.view(name)
            self.assertEqual((current["username"], current["can_vote"]), (name, name != HOST))
            self.assertEqual((current["number"], current["floor"], current["execution"]["scene"]),
                             (4, 20, "progress"))

    def call(self, who, path, data=None, code=200):
        status, response = self.app.call(path, data, **self.sessions[who])
        self.assertEqual(status, code, (path, response.get("error")))
        return response

    def view(self, who):
        return self.call(who, f"{OPINIONS}?topic_id={TOPIC}&week={WEEK}")

    def vote(self, who, view, decision, note, code=200):
        return self.call(who, OPINIONS, dict(**SUBJECT, number=view["number"], material=view["material"],
                                              review_scene=view["execution"]["scene"], decision=decision,
                                              note=note), code)

    def old_vote(self):
        self.when = "2026-12-29T06:22:56+00:00"
        old = self.view(ZZ)
        saved = self.vote(ZZ, old, "提醒更新", NOTE)
        self.assertEqual(saved["votes"], {"提醒更新": 1})
        self.vote(ZZ, old, "暂无沟通", "模拟旧页覆盖", 409)
        return saved

    def check_original(self, current, needs_review):
        prior, = [r for r in current["period_reviews"] if r["number"] == 4]
        self.assertEqual(prior["floor"], 20)
        row, = prior["items"]
        self.assertEqual((row["username"], row["note"], row["decision"]), (ZZ, NOTE, "提醒更新"))
        self.assertEqual(row["basis"]["floor"], 20)
        self.assertEqual(row["updated_at"], "2026-12-29T06:22:56+00:00")
        self.assertIs(row["needs_review"], needs_review)
        self.assertEqual(current["pending_reviewers"], [ZZ] if needs_review else [])
        self.assertEqual(current["period_reviewers"], 1)

    def test_scene_correction_preserves_original_and_member_reconfirms(self):
        stale = self.old_vote()
        self.when = "2026-12-29T07:45:32+00:00"
        host = self.view(HOST)
        request = dict(**SUBJECT, number=4, token=host["scene_edit"]["token"], review_scene="final")
        self.call(HOST, "/api/meeting-items/scene", request)
        for name in self.sessions:
            current = self.view(name)
            self.assertEqual((current["number"], current["votes"]), (5, {}))
            self.check_original(current, True)
        self.when = "2026-12-29T09:10:00+00:00"
        self.call(HOST, REFRESH, SUBJECT)
        self.fetch.assert_called_once_with(TOPIC)
        self.vote(ZZ, stale, "提醒更新", "误覆盖", 409)
        for name in self.sessions:
            current = self.view(name)
            self.assertEqual(current["number"], 5)
            self.assertEqual(current["materials"]["latest_floor"], 23)
            self.assertEqual(current["materials"]["basis_floor"], 23)
            self.assertFalse(current["materials"]["pending"])
            self.assertEqual(current["execution"]["scene"], "final")
            self.assertEqual(current["votes"], {})
            self.check_original(current, True)
        self.when = "2026-12-29T10:00:00+00:00"
        self.vote(HOST, self.view(HOST), "通过并结项", "无表决权", 403)
        self.vote(ZZ, self.view(ZZ), "待补充说明", NOTE)
        for name in self.sessions:
            current = self.view(name)
            self.check_original(current, False)
            self.assertEqual(current["opinion_bases"][ZZ]["floor"], 23)
            self.assertEqual(current["votes"], {"待补充说明": 1})
            self.assertEqual(current["majority"], "")
        self.assertFalse(self.store.review_drafts())
        self.assertFalse(self.store.query("SELECT * FROM sync_jobs"))

    def test_targeted_refresh_rejects_partial_then_discovers_new_request(self):
        self.old_vote()
        self.when = "2026-12-29T09:10:00+00:00"
        self.call(HANS, REFRESH, SUBJECT, 403)
        self.fetch.assert_not_called()
        self.fetch.return_value = dict(self.topic, _fetch_incomplete=True)
        self.call(HOST, REFRESH, SUBJECT, 409)
        failed = self.view(ZZ)
        self.assertEqual(failed["votes"], {"提醒更新": 1})
        self.assertTrue(failed["materials"]["pending"])
        self.assertIn("不完整", failed["materials"]["reason"])
        self.vote(ZZ, failed, "暂无沟通", "未确认材料", 409)
        self.fetch.return_value = self.topic
        self.call(HOST, REFRESH, SUBJECT)
        current = self.view(YIXIU)
        self.assertEqual((current["materials"]["latest_floor"], current["execution"]["scene"]), (23, "final"))
        self.assertEqual(current["votes"], {})
        self.check_original(current, True)
        self.call(HOST, REFRESH, SUBJECT)
        self.assertEqual(self.view(HANS)["number"], current["number"])
        self.check_original(self.view(HANS), True)

    def test_scan_discovers_new_material_without_replacing_the_voted_basis(self):
        self.old_vote()
        prior = self.view(HANS)
        self.when = "2026-12-29T09:10:00+00:00"
        result = dict(errors=[], new_projects=[], transitions=[])
        independent_scan.scan(self.store, legacy.load_cache(), result, lambda post: True, self.fetch, server.utcnow)
        self.fetch.assert_called_once_with(TOPIC)
        self.assertFalse(result["errors"])
        self.assertEqual([(r["topic_id"], r["before"], r["after"]) for r in result["agenda_review"]],
                         [(TOPIC, 20, 23)])
        with self.store.read_snapshot() as conn:
            observation = forum_intake.read(conn, TOPIC)
            self.assertEqual(observation["posts"]["23"]["post_id"], 28799)
        seen = self.view(HANS)
        materials = seen["materials"]
        self.assertEqual((materials["basis_floor"], materials["latest_floor"]), (20, 23))
        self.assertEqual(materials["changed_floors"], [23])
        self.assertTrue(materials["pending"])
        self.assertNotEqual(materials["version"], prior["materials"]["version"])
        self.assertEqual(seen["items"], prior["items"])
        self.vote(HANS, prior, "提醒更新", "旧材料不能继续投票", 409)
        self.vote(HANS, seen, "提醒更新", "新楼尚未采用", 409)
        self.when = "2026-12-29T09:12:00+00:00"
        self.call(HOST, REFRESH, SUBJECT)
        self.check_original(self.view(HANS), True)
        self.assertFalse(self.store.query("SELECT * FROM sync_jobs"))

    def test_newer_panel_clock_cannot_hide_a_captured_application(self):
        self.old_vote()
        stale = self.view(HANS)
        self.when = "2026-12-29T09:10:00+00:00"
        forum_intake.capture(self.store, legacy.load_cache()["classified"]["in_progress"][0], self.topic, self.when)
        with self.store.transaction() as conn:
            panel = server.review_calendar.get(conn, "panel_posts:" + TOPIC)
            self.assertEqual(panel["floor"], 20)
            server.review_calendar.put(conn, "panel_posts:" + TOPIC,
                                       dict(panel, at="2026-12-29T09:11:00+00:00"))
        for who in self.sessions:
            seen = self.view(who)
            materials = seen["materials"]
            self.assertEqual((materials["basis_floor"], materials["latest_floor"]), (20, 23))
            self.assertEqual(materials["changed_floors"], [23])
            self.assertIn("第 20 楼", materials["reason"])
            self.assertIn("第 23 楼", materials["reason"])
            self.assertEqual(seen["items"], stale["items"])
        self.vote(HANS, stale, "提醒更新", "不能覆盖新材料", 409)
        self.fetch.assert_not_called()
        self.when = "2026-12-29T09:12:00+00:00"
        self.call(HOST, REFRESH, SUBJECT)
        current = self.view(YIXIU)
        self.assertFalse(current["materials"]["pending"])
        self.assertEqual(current["execution"]["scene"], "final")
        self.check_original(current, True)

    def test_reminder_with_newer_talk_link_requires_check_without_retargeting(self):
        old = self.view(ZZ)
        for link in ("https://talk.nervos.org/t/11308/23", "https://talk.nervos.org/t/cellcat/11308/23?u=zz"):
            error = self.vote(ZZ, old, "提醒更新", "请核对 " + link, 409)["error"]
            self.assertIn("第 20 楼", error)
            self.assertIn("第 23 楼", error)
        self.assertFalse(self.view(HOST)["items"])
        self.fetch.assert_not_called()
        # A committee reply after the last applicant floor has been verified.
        stream = self.topic["post_stream"]
        first = dict(self.topic, posts_count=22, highest_post_number=22,
                     post_stream=dict(posts=stream["posts"][:-1], stream=stream["stream"][:-1]))
        forum_intake.capture(self.store, legacy.load_cache()["classified"]["in_progress"][0], first, self.when)
        note = "https://talk.nervos.org/t/11308/20 https://talk.nervos.org/t/10644/30 https://talk.nervos.org/t/11308/22"
        current = self.vote(ZZ, self.view(ZZ), "提醒更新", note)
        self.call(ZZ, OPINIONS, dict(**SUBJECT, number=current["number"], material=current["material"], note=link))
        seen = self.view(YIXIU)
        self.assertEqual((seen["floor"], seen["votes"]), (20, {"提醒更新": 1}))
        self.assertEqual(seen["items"][0]["note"], link)

    def test_reminder_conflicting_with_known_final_application_is_not_submitted(self):
        self.when = "2026-12-29T09:10:00+00:00"
        self.call(HOST, REFRESH, SUBJECT)
        host = self.view(HOST)
        self.assertEqual(host["execution"]["scene"], "final")
        self.call(HOST, "/api/meeting-items/scene", dict(**SUBJECT, number=host["number"],
                  token=host["scene_edit"]["token"], review_scene="progress"))
        current = self.view(ZZ)
        self.assertIn("第 23 楼有最终验收申请", current["execution"]["reminder_conflict"])
        self.assertNotIn("日常催更", current["execution"]["warning"])
        self.assertIn("核对评审事项", self.vote(ZZ, current, "提醒更新", "请跟进", 409)["error"])
        self.assertFalse(self.view(HANS)["votes"])
        self.vote(ZZ, current, "暂无沟通", "待核对")

    def test_correction_at_identical_clock_tick_cannot_reactivate_the_old_vote(self):
        self.old_vote()
        host = self.view(HOST)
        self.call(HOST, "/api/meeting-items/scene", dict(**SUBJECT, number=4,
                  token=host["scene_edit"]["token"], review_scene="final"))
        current = self.view(ZZ)
        self.assertEqual(current["votes"], {})
        self.check_original(current, True)
        self.assertEqual(current["period_reviews"][0]["items"][0]["basis"]["floor"], 20)
        self.vote(ZZ, current, "待补充说明", NOTE)
        self.assertEqual(self.view(HANS)["votes"], {"待补充说明": 1})
