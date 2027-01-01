"""Read-only project traces over real loopback sessions, without external writes.

For full public captures set SPARK_CELLCAT_TOPIC, SPARK_TRANFR_TOPIC and
SPARK_SAIL_TOPIC to the merged JSON windows of Talk 11308/23, 10644/30 and
10562/34 respectively. Member actions, draft text and post edits are simulated.
"""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_cellcat_replay as cell
import test_matters_replay as matters
from spark_web import forum_intake, liaison_corpus, review_publication
from spark_web.forum import clean_html


HOST, A, B, C = matters.HOST, matters.A, matters.B, matters.C
PATH = "/api/projects/lifecycle?topic_id="
SAIL = "10562"


def sail_capture():
    path = os.getenv("SPARK_SAIL_TOPIC")
    if path:
        topic = json.loads(Path(path).read_text(encoding="utf-8"))
        posts = topic["post_stream"]["posts"]
        if (topic["id"] != int(SAIL) or [p["post_number"] for p in posts] != list(range(1, 35))
                or [p["id"] for p in posts] != topic["post_stream"]["stream"]
                or any(p["topic_id"] != int(SAIL) for p in posts)
                or posts[-1]["id"] != 27545 or "结项报告" not in posts[-1]["cooked"]):
            raise ValueError("Expected CKB-VM Sail through #34")
        return topic

    # In CI retain the public post index and short excerpts only. Both hashes
    # also appear in the closing report. These mentions are not ledger entries.
    ids = [25472, 25660, 25691, 25692, 25711, 25747, 25748, 25749, 25753, 25760, 25768,
           25769, 25782, 25807, 25891, 25893, 25894, 25895, 25943, 26024, 26033, 26065,
           26066, 26175, 26457, 26604, 26723, 26773, 26774, 27108, 27128, 27196, 27210, 27545]
    first = "0x81f929ea78fac0c6a25c17efd568abd63b2d603fdb99fdefe7125cae7ae245e3"
    last = "0x3581b5e85a4582a4839097f1e049463a18ff86119180157836d3ab170da48b5a"
    posts = [dict(topic_id=int(SAIL), post_number=i, id=k, hidden=True) for i, k in enumerate(ids, 1)]
    for floor, author, at, excerpt in (
            (1, "TinyuengKwan", "2026-07-31T16:37:29.584Z", "重新申请说明"),
            (2, C, "2026-08-12T09:41:49.733Z", "委员会经过讨论，决定批准 CKB-VM Sail Validation Sprint"),
            (5, C, "2026-08-14T02:22:55.717Z", "初始支付 20% 1,204,920 CKB " + first),
            (33, HOST, "2026-11-06T02:04:46.506Z", "The final installment ：80% ，963,856 CKB " + last),
            (34, HOST, "2026-11-18T10:53:04.133Z", "CKB-VM Sail Validation Sprint 项目结项报告 " + first + " " + last)):
        posts[floor-1].update(hidden=False, username=author, created_at=at, cooked=excerpt)
    return dict(id=int(SAIL), highest_post_number=34, posts_count=34, post_stream=dict(posts=posts, stream=ids))


class LifecycleReplay(unittest.TestCase):
    def setUp(self):
        self.m = matters.MatterReplay()
        self.addCleanup(self.m.doCleanups)
        self.m.setUp()
        self.f = self.m.f
        self.f.when = "2026-12-29T07:00:00+00:00"
        # Preserve four independent one-time-code logins, and give the three
        # bound voters the same team role as a production wallet-only login.
        with self.f.store.transaction() as db:
            self.assertEqual(db.execute(
                "UPDATE users SET role='operator' WHERE forum_username IN (?,?,?)", (A, B, C)).rowcount, 3)

    def read(self, who=HOST, topic=cell.TOPIC):
        view = self.f.call(who, PATH + topic)
        self.assertEqual(view["topic_id"], topic)
        self.assertTrue(view["revision"])
        events = view["events"]
        self.assertTrue(events)
        self.assertEqual(len(events), len({row["id"] for row in events}))
        for event in events:
            self.assertTrue({"id", "kind", "at", "title", "detail", "source"} <= event.keys())
        return view

    def all_members(self, topic=cell.TOPIC):
        def database():
            with self.f.store.read_snapshot() as db:
                return list(db.iterdump())
        original, calls = database(), self.f.fetch.call_count
        host = self.read(HOST, topic)
        for name in (A, B, C):
            other = self.read(name, topic)
            self.assertEqual(other["revision"], host["revision"])
            self.assertEqual(other["events"], host["events"])
        self.assertEqual(self.f.fetch.call_count, calls)
        self.assertEqual(database(), original)
        return host

    def test_corrected_scene_keeps_original_round_basis_after_member_reconfirms(self):
        previous = self.f.old_vote()
        self.f.when = "2026-12-29T07:45:32+00:00"
        token = self.f.view(HOST)["scene_edit"]["token"]
        self.f.call(HOST, "/api/meeting-items/scene",
                    dict(**cell.SUBJECT, number=4, token=token, review_scene="final"))
        self.f.when = "2026-12-29T09:10:00+00:00"
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        changed = self.read(B)
        self.f.vote(C, previous, "提醒更新", "模拟旧页面提交", 409)
        self.assertEqual(self.read(C)["revision"], changed["revision"])
        self.f.when = "2026-12-29T10:00:00+00:00"
        self.f.vote(C, self.f.view(C), "待补充说明", "本人重新核对第 23 楼")
        after = self.all_members()
        self.assertNotEqual(after["revision"], changed["revision"])
        ballots = [r for r in after["events"] if r["kind"] == "opinion" and r["actor"] == C]
        self.assertCountEqual([(r["week"], r["round"], r["floor"], r["decision"], r["historical"])
                               for r in ballots],
                              [(cell.WEEK, "4", 20, "提醒更新", True), (cell.WEEK, "5", 23, "待补充说明", False)])
        self.assertTrue(all(r["material_version"] for r in ballots))
        self.assertEqual(len({r["material_version"] for r in ballots}), 2)
        self.assertEqual(self.f.view(A)["votes"], {"待补充说明": 1})
        self.m.no_formal_decision()

    def test_distinct_subjects_history_and_independent_payment_in_another_project(self):
        captured = self.m.act(C, "discover", self.m.view(C)["matters"])
        added = self.m.act(A, "propose", captured["matters"], kind="final", floor=23, code=409)
        self.assertNotIn("events", added)
        self.m.act(A, "propose", self.m.view(A)["matters"], kind="final", floor=23)
        self.m.ballot(A, matters.subject(self.m.view(A), "final"), "通过并结项", "模拟同意")
        self.m.ballot(B, matters.subject(self.m.view(B), "final"), "待补充说明", "模拟补充")
        self.m.ballot(HOST, matters.subject(self.m.view(HOST), "final"), "", "模拟协调留言")
        self.f.when = "2026-12-29T08:00:00+00:00"
        self.m.ballot(B, matters.subject(self.m.view(B), "final"), "通过并结项", "补充复核后更新")
        self.m.no_formal_decision()
        self.m.load_tranfr()
        self.m.ballot(C, matters.subject(self.m.view(C), "payment", 30), "暂缓拨款", "模拟金额核对")
        cell_view = self.all_members()
        tranfr_view = self.all_members(matters.TRANFR)
        opinions = [r for r in cell_view["events"] if r["kind"] == "opinion"]
        self.assertCountEqual([(r["actor"], r["decision"]) for r in opinions],
                              [(A, "通过并结项"), (B, "待补充说明"), (B, "通过并结项"), (HOST, "")])
        self.assertTrue(all(r["floor"] == 23 and r["matter_kind"] == "final" for r in opinions))
        self.assertTrue(any(r["kind"] == "matter" and r["floor"] == 23 for r in cell_view["events"]))
        payment, = [r for r in tranfr_view["events"] if r["kind"] == "opinion"]
        self.assertEqual((payment["actor"], payment["floor"], payment["matter_kind"]), (C, 30, "payment"))
        for view in (cell_view, tranfr_view):
            self.assertFalse(any(r["kind"] == "decision" for r in view["events"]))
        self.m.no_formal_decision()

    def test_same_floor_edit_tracks_both_versions_and_stale_read(self):
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        before = self.read(A)
        original, = [r for r in before["events"] if r["kind"] == "post" and r["floor"] == 23]
        self.f.when = "2026-12-29T08:00:00+00:00"
        post = self.f.topic["post_stream"]["posts"][-1]
        post["cooked"] += "<p>模拟在同楼补充 M4 验收材料。</p>"
        post["updated_at"] = self.f.when
        self.m.act(B, "discover", self.m.view(B)["matters"])
        after = self.all_members()
        prior, = [r for r in after["events"] if r["kind"] == "post_revision" and r["floor"] == 23]
        latest, = [r for r in after["events"] if r["kind"] == "post" and r["floor"] == 23]
        self.assertEqual(prior["version"], original["version"])
        self.assertNotEqual(latest["version"], original["version"])
        self.assertNotEqual(before["revision"], after["revision"])
        error = self.f.call(C, PATH + cell.TOPIC + "&revision=" + before["revision"], code=409)
        self.assertNotIn("events", error)

    def test_review_comments_and_draft_body_are_never_copied_into_trace(self):
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        draft = self.f.call(HOST, "/api/drafts", dict(topic_id=cell.TOPIC, title="CellCat",
                            content="请补充验收依据 PRIVATE_DRAFT", analysis="PRIVATE_ANALYSIS"))["id"]
        view = self.read(HOST)
        url = f"/api/drafts/item?id={draft}&proposal=0"
        first = self.f.call(A, url)
        self.f.call(A, "/api/drafts/comment", dict(id=draft, revision=first["revision"],
                                                    start=0, end=2, body="PRIVATE_COMMENT"))
        second = self.f.call(B, url)
        self.f.call(B, "/api/drafts/reviewed", dict(id=draft, revision=second["revision"]))
        checked = self.all_members()
        self.assertNotEqual(view["revision"], checked["revision"])
        self.assertNotIn("PRIVATE_", json.dumps(checked))
        entries = [r for r in checked["events"] if r.get("draft_id") == draft]
        self.assertTrue(any(r["kind"] == "draft" for r in entries))
        self.assertTrue(any(r["kind"] == "comment" and r["actor"] == A for r in entries))
        self.assertTrue(any(r["kind"] == "review" and r["actor"] == B for r in entries))
        self.assertFalse(any(r["kind"] == "reply" for r in entries))
        self.assertIn("PRIVATE_DRAFT", self.f.call(C, url)["draft_content"])

    def test_prior_decision_to_four_reviews_and_existing_reply_excludes_followup(self):
        # Simulated minutes and reviews. The local publication record refers to
        # a real pre-existing post in a frozen capture, never to a live writer.
        f = self.f
        resolution = dict(project="CellCat", decision="肯定与鼓励", review_scene="progress",
                          note="持续更新项目周报", round="3", main_post_url="https://talk.nervos.org/t/11308")
        f.app.data["meetings"] = [dict(id="mockmeeting", date="2026-12-22",
                                       title="模拟历史讨论", resolutions=[resolution])]
        forum_intake.capture(f.store, dict(id=int(cell.TOPIC), author=cell.OWNER), f.topic, f.when)
        queue = f.call(HOST, "/api/drafts?work=1")
        source, = [v for v in queue["undrafted"] if v.get("topic_id") == cell.TOPIC]
        post, = [p for p in f.topic["post_stream"]["posts"] if p["post_number"] == 22]
        draft_id = f.call(HOST, "/api/drafts", dict(topic_id=cell.TOPIC, title="CellCat",
                          content=clean_html(post["cooked"]), source=source))["id"]
        item = f"/api/drafts/item?id={draft_id}&proposal=0"
        for member in (A, B, C, HOST):
            doc = f.call(member, item)
            f.call(member, "/api/drafts/reviewed", dict(id=draft_id, revision=doc["revision"]))
        doc = f.call(HOST, item)
        with patch.object(review_publication, "_request_json", return_value=f.topic), \
                patch.object(liaison_corpus, "ingest"):
            f.call(HOST, "/api/drafts/publication",
                   dict(id=draft_id, revision=doc["revision"], previous_post_id=doc["published_post_id"],
                        url="https://talk.nervos.org/t/11308/22"))

        events = self.all_members()["events"]
        prior, = [e for e in events if e["kind"] == "round" and e["round"] == "3"]
        decision, = [e for e in events if e["kind"] == "decision"]
        draft, = [e for e in events if e["kind"] == "draft"]
        reviews = [e for e in events if e["kind"] == "review"]
        reply, = [e for e in events if e["kind"] == "reply"]
        self.assertIn(prior["id"], decision["related"])
        self.assertIn(decision["id"], draft["related"])
        self.assertCountEqual([e["actor"] for e in reviews], [A, B, C, HOST])
        for row in reviews + [reply]:
            self.assertEqual(row["draft_id"], draft_id)
            self.assertIn(draft["id"], row["related"])
        self.assertEqual((reply["floor"], reply["post_id"]), (22, post["id"]))

    def test_forum_only_tx_references_do_not_create_receipts_or_committee_decisions(self):
        source = sail_capture()
        card = dict(id=int(SAIL), author="TinyuengKwan", title="CKB-VM Sail", highest_post_number=34)
        forum_intake.capture(self.f.store, card, source, self.f.when)
        result = self.all_members(SAIL)
        observed = [(r["kind"], r["floor"]) for r in result["events"] if r["kind"] in ("proposal", "post")]
        for target in (("proposal", 1), ("post", 2), ("post", 5), ("post", 33), ("post", 34)):
            self.assertIn(target, observed)
        self.assertFalse({r["kind"] for r in result["events"]} & {"decision", "proof", "reference", "approval"})
        self.assertFalse(self.f.store.review_drafts())

    def test_readonly_scope_and_no_cross_topic_fallback(self):
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        url = PATH + cell.TOPIC
        with self.f.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE forum_username=?", (A,))
        self.assertEqual(self.f.app.call(url, authenticated=False)[0], 401)
        self.assertNotIn("events", self.f.call(A, url, code=403))
        self.assertNotIn("events", self.f.call(B, url, data={"topic_id": cell.TOPIC}, code=405))
        for bad in ("", "011308", "11308&topic_id=10644", "11308&topic%5Fid=11308"):
            self.assertNotIn("events", self.f.call(C, PATH + bad, code=400))
        self.assertNotIn("events", self.f.call(HOST, PATH + "999999", code=404))
        self.assertEqual(self.read(C)["topic_id"], cell.TOPIC)

    def test_paymod_indexed_gap_is_not_a_lost_update(self):
        path = os.environ.get("SPARK_PAYMOD_TOPIC")
        if path:
            topic = json.loads(Path(path).read_text(encoding="utf-8"))
        else:
            ids = [28051, 28389, 28402, 28453, 28454, 28688]
            rows = [dict(topic_id=11421, post_number=n, id=i, hidden=True)
                    for n, i in zip((1, 3, 4, 5, 6, 7), ids)]
            for row, text in [(rows[0], "PayMOD"), (rows[-1], "Week 1 (M1) progress update")]:
                row.update(username="hardik", hidden=False, cooked=text, created_at="2026-12-24T14:04:00Z")
            topic = dict(id=11421, highest_post_number=7, posts_count=6, post_stream=dict(posts=rows, stream=ids))
        entry = dict(id=11421, author="hardik")
        for attempt in range(2):
            sample = forum_intake.capture(self.f.store, entry, topic, self.f.when)
            self.assertEqual((sample["highest"], sample["visible_count"], sample["gaps"]), (7, 6, [[2, 2]]))
            if attempt:
                self.assertFalse(sample["added"])
        view = self.all_members("11421")
        self.assertEqual(view["forum"]["gaps"], [[2, 2]])
        self.assertTrue(any(r.get("floor") == 7 and r["post_id"] == 28688 for r in view["events"]))
        self.assertFalse(any(r.get("floor") == 2 for r in view["events"]))
