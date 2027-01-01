"""Status observations are scoped to committee views, not write decisions."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_lifecycle_replay as replay
from spark_web import forum_intake, legacy, project_tracking, stage_consistency, tracking_review


def board_post(topic, expected):
    root = os.environ.get("SPARK_PUBLIC_DIR")
    if root:
        data = json.loads((Path(root) / (topic + ".json")).read_text(encoding="utf-8"))
        tags = [t["name"] if isinstance(t, dict) else t for t in data["tags"]]
        assert data["id"] == int(topic) and expected.lower() in [t.lower() for t in tags], tags
    return dict(id=int(topic), title="Talk " + topic, tags=[expected])


class Consistency(unittest.TestCase):
    def test_four_sessions_read_the_same_differences_without_state_changes(self):
        env = replay.LifecycleReplay()
        self.addCleanup(env.doCleanups)
        env.setUp()
        tracking = dict(projects=[dict(topic_id=t, current_status=s, stages=[]) for t, s in (
            ("11041", "In-Progress"), ("11453", "Pending"), ("10789", "Pending"))])
        board = dict(board_whitelist={}, classified=dict(
            completion=[board_post("11041", "Completion")],
            in_progress=[board_post("11453", "In-Progress")],
            closure=[board_post("10789", "Closure")]))
        for row in tracking["projects"]:
            topic = row["topic_id"]
            root = os.environ.get("SPARK_PUBLIC_DIR")
            source = json.loads((Path(root) / (topic + ".json")).read_text(encoding="utf-8")) if root else dict(
                id=int(topic), post_stream=dict(posts=[dict(id=int(topic), post_number=1, username="applicant",
                    cooked="Fixture", created_at="2026-12-01T00:00:00Z")]))
            forum_intake.capture(env.f.store, {"id": topic}, source, "2026-12-29T15:30:00Z")
        with patch.object(project_tracking, "load", return_value=tracking), patch.object(legacy, "load_cache", return_value=board):
            with env.f.store.read_snapshot() as conn:
                view = tracking_review.preview(tracking, board, conn=conn)
            for row, status in zip(view["projects"], ("Completion", "In-Progress", "Closure")):
                info = row["stage_check"]
                self.assertTrue(info["needs_review"])
                self.assertEqual(info["effective"], status)
                self.assertEqual(env.all_members(row["topic_id"])["stage_check"], info)
            self.assertNotIn("stage_check", tracking["projects"][0])

    def test_preserve_terminal_and_related_topics_and_surface_conflicts(self):
        check = stage_consistency.Checks(None, (), {"1": "In-Progress", "2": "申请人有话说"})
        self.assertEqual(check.check("1", dict(current_status="Closure"))["effective"], "Closure")
        self.assertTrue(check.check("2", dict(current_status="Completion"))["related"])
        check.decisions["1"].add("Completion")
        self.assertEqual(check.check("1", {})["effective"], "Completion")
        check.decisions["1"].add("Closure")
        self.assertTrue(check.check("1", {})["needs_review"])
        self.assertFalse(check.check("1", {})["decision"])

    def test_a_review_request_or_unconfirmed_result_is_not_a_terminal_decision(self):
        for r in [dict(decision="通过并结项"), dict(decision="申请结项", review_scene="final"),
                  dict(decision="通过并结项", review_scene="final", past_round=True),
                  dict(decision="关停项目", review_scene="final", status="待核对")]:
            self.assertFalse(stage_consistency._terminal(r))
