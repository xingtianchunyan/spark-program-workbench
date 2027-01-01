"""PDS-Anchor, Data.cell and PagePay public material, with simulated board roles and edits."""
from copy import deepcopy
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, call

import test_review_thread as thread
from spark_web import (forum_intake, independent_scan, mcp_history, reference_text, review_calendar,
                       review_materials, review_opening)
from spark_web.storage import ReviewConflict
from tools import source_archive


ONE, MULTI, PENDING = "11552", "11526", "11403"
URL = "/api/meeting-items/thread?topic_id="
AT = "2026-12-29T18:00:00+00:00"
LATER = "2026-12-29T19:00:00+00:00"


def material(topic):
    archive = os.getenv("SPARK_PUBLIC_ARCHIVE")
    if archive:
        return source_archive.Archive(Path(archive) / "talk", offline=True).fetch(
            f"https://talk.nervos.org/t/{topic}.json")
    # Same public first-floor identifiers with short visible excerpts for offline CI.
    pid, uid, name, title, excerpt, stamp = {
        ONE: (28592, 4531, "nghiadang391", "PDS-Anchor", "I want to build PDS-Anchor",
              "2026-12-23T03:02:30.504Z"),
        MULTI: (28519, 4673, "Data.cell", "Data.cell", "English first · 中文版见下文",
                "2026-12-21T02:19:32.121Z"),
        PENDING: (28007, 4590, "Rendevor", "PagePay", "1. Project Overview", "2026-12-02T00:20:36.494Z")
    }[topic]
    first = dict(id=pid, topic_id=int(topic), post_number=1, user_id=uid, username=name,
                 created_at=stamp, cooked=excerpt)
    return dict(id=int(topic), title=title, post_stream=dict(posts=[first], stream=[pid]))


def card(data):
    post = data["post_stream"]["posts"][0]
    return dict(id=data["id"], title=data["title"], original_poster_id=post["user_id"])


class Opening(unittest.TestCase):
    def setUp(self):
        run = thread.ReadThread()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.f, self.snapshot = run.f, run.snapshot
        self.store = self.f.store
        self.source = {n: material(n) for n in (ONE, MULTI, PENDING)}
        self.cards = {n: card(self.source[n]) for n in self.source}
        self.fetch = Mock(side_effect=lambda key, **kw: deepcopy(self.source[key]))

    def scan(self, *, stamp=AT, submitted=(), pre=(ONE,), **others):
        group = dict(pre_review=[self.cards[n] for n in pre], **others.pop("spark", {}))
        board = dict(classified=dict(submitted=[self.cards[n] for n in submitted], spark_program=group, **others))
        result = dict(errors=[])
        independent_scan.scan(self.store, board, result, lambda p: not p.get("related"),
                              self.fetch, lambda: stamp)
        return result

    def get(self, topic=ONE, who=thread.HOST, extra="", code=200):
        return self.f.call(who, URL + topic + "&week=2026-12-23" + extra, code=code)

    def test_one_copy_per_topic_real_members_no_ballot_basis_or_quote(self):
        with self.store.read_snapshot() as conn:
            before = review_materials.status(conn, ONE, "2026-12-23")
        result = self.scan(submitted=(MULTI,), pre=(ONE, ONE, MULTI))
        self.assertFalse(result["errors"])
        self.assertCountEqual(self.fetch.call_args_list, [call(n, ingest=False) for n in (ONE, MULTI)])
        stored = self.snapshot()
        for who in self.f.sessions:
            for topic in (ONE, MULTI):
                view = self.get(topic, who)
                self.assertEqual((view["source"], view["opening_status"]), ("review_opening", "available"))
                self.assertFalse(view["complete"] or view["personal"]["available"] or view["adopted"]["available"])
                self.assertEqual(view["evidence"]["items"], [])
                row, = view["posts"]
                self.assertEqual((row["post_id"], row["floor"], row["role"]),
                                 (28592 if topic == ONE else 28519, 1, "applicant"))
                self.assertIn("PDS-Anchor" if topic == ONE else "English first", row["text"])
                self.assertEqual(self.get(topic, who, "&floor=1")["posts"][0]["text"], row["text"])
                ref = dict(topic_id=topic, floor=1, post_id=row["post_id"], revision=row["revision"], start=0, end=4)
                with self.store.read_snapshot() as conn, self.assertRaises(ReviewConflict):
                    reference_text.validate(conn, topic, [ref])
        self.assertEqual(self.snapshot(), stored)
        self.scan(submitted=(MULTI,), pre=(ONE,))
        self.assertEqual(self.snapshot(), stored)
        with self.store.read_snapshot() as conn:
            self.assertFalse(forum_intake.read(conn, ONE))
            self.assertEqual(review_materials.status(conn, ONE, "2026-12-23"), before)

    def test_formal_archives_and_exclusions_win(self):
        result = self.scan(submitted=(PENDING, MULTI), pre=(PENDING, MULTI, ONE),
                           pending=[self.cards[PENDING]], spark=dict(official=[self.cards[MULTI]]),
                           rejection=[self.cards[ONE]])
        self.assertFalse(result["errors"])
        self.fetch.assert_called_once_with(PENDING)
        self.assertEqual(self.get(PENDING)["source"], "forum_intake")
        self.fetch.reset_mock()
        self.cards[ONE]["related"] = True
        self.scan(pre=(PENDING, ONE, MULTI), spark=dict(non_proposal=[self.cards[MULTI]]))
        self.fetch.assert_not_called()

    def test_latest_opening_does_not_certify_or_mix_in_an_old_mcp_thread(self):
        with self.store.transaction() as conn:
            for topic in (ONE, MULTI):
                mcp_history.persist_topic(conn, topic, AT, [
                    dict(floor=1, at=AT, role="applicant", text="旧首楼"),
                    dict(floor=2, at=AT, role="community", text="旧二楼", partial=topic == MULTI)])
        old = self.get()
        self.assertTrue(old["complete"])
        self.scan(stamp=LATER, pre=(ONE, MULTI))
        self.get(extra="&after=1&snapshot=" + old["snapshot"], code=409)
        for who in self.f.sessions:
            for topic in (ONE, MULTI):
                view = self.get(topic, who)
                self.assertEqual((view["source"], view["observed_at"]), ("review_opening", LATER))
                self.assertFalse(view["complete"] or view["stale"] or view["gaps"])
                self.assertEqual(view["total"], 1)
                self.assertEqual(view["posts"][0]["post_id"], 28592 if topic == ONE else 28519)
                self.get(topic, who, "&floor=2", code=404)
        review_materials.record_failure(self.store, ONE, "2026-12-29T20:00:00Z", "模拟复核失败")
        stale = self.get()
        self.assertEqual(stale["opening_status"], "stale")
        self.assertFalse(stale["available"])
        self.assertNotIn("旧二楼", str(stale))

    def test_newer_agenda_cannot_restore_an_omitted_opening(self):
        self.scan()
        with self.store.transaction() as conn:
            mcp_history.persist_topic(conn, ONE, LATER, [dict(floor=2, at=LATER, role="community", text="新二楼")])
        recent = self.get()
        self.assertEqual(recent["source"], "agenda")
        first, second = recent["posts"]
        self.assertTrue(first["restricted"])
        self.assertFalse(recent["complete"])
        self.assertNotIn("text", first)
        self.assertEqual(second["text"], "新二楼")
        self.fetch.side_effect = RuntimeError
        self.scan(stamp="2026-12-29T20:00:00Z")
        failed = self.get()
        self.assertFalse(failed["available"])
        self.assertEqual(failed["opening_status"], "failed")
        self.get(extra="&floor=2", code=404)

    def test_edits_are_not_historical_material_and_hidden_text_never_falls_back(self):
        self.scan()
        initial = self.get()
        post = self.source[ONE]["post_stream"]["posts"][0]
        post.update(cooked="模拟新版申请", updated_at="2026-12-29T18:30:00Z")
        self.scan(stamp=LATER)
        self.assertEqual(self.get()["posts"][0]["text"], "模拟新版申请")
        self.get(extra="&after=1&snapshot=" + initial["snapshot"], code=409)
        self.get(extra="&floor=1&revision=" + initial["posts"][0]["revision"], code=404)
        with self.store.transaction() as conn:
            mcp_history.persist_topic(conn, ONE, AT, [dict(floor=1, at=AT, role="applicant", text="旧摘要")])
        post["hidden"] = True
        self.scan(stamp="2026-12-29T20:00:00Z")
        hidden = self.get()
        self.assertEqual(hidden["opening_status"], "restricted")
        self.assertFalse(hidden["available"])
        self.assertNotIn("text", hidden["posts"][0])
        self.assertNotIn("模拟新版申请", self.store.get_meta(review_opening.PREFIX + ONE))
        self.assertNotIn("旧摘要", str(hidden))

    def test_rejected_or_failed_capture_does_not_expose_old_copy_or_affect_other_topics(self):
        self.scan()
        first = self.source[ONE]["post_stream"]["posts"][0]
        for patch in (dict(topic_id=11526), dict(id=28519), dict(user_id=4673),
                      dict(created_at="2027-01-01T00:00:00Z"), dict(post_number=2)):
            with self.subTest(patch=patch):
                old = first.copy()
                first.update(patch)
                result = self.scan(pre=(ONE, MULTI), stamp=LATER)
                self.assertEqual(len(result["errors"]), 1)
                self.assertFalse(self.get()["available"])
                self.assertTrue(self.get(MULTI)["available"])
                first.update(old)
        self.fetch.side_effect = RuntimeError("private upstream detail")
        result = self.scan(stamp="2026-12-29T20:00:00Z")
        self.assertNotIn("private upstream", str(result))
        self.assertEqual(self.get()["opening_status"], "failed")
        with self.store.read_snapshot() as conn:
            self.assertFalse(review_calendar.get(conn, forum_intake.REVIEW_FAILURE + ONE))
