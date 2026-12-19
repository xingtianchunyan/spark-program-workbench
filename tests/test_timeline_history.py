"""No private timeline fixtures. Derive synthetic rows from public topic references."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from deploy.railway import start
from spark_web import legacy, mcp_timeline, project_tracking as tracking, tracking_review as review
from spark_web import timeline_history as history, timeline_maintenance as job


class HistoricalReview(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state"
        directory.mkdir()
        self.path = directory / "project_tracking.json"
        self.enterContext(patch.object(tracking, "PROJECT_TRACKING_PATH", self.path))
        self.board = {"classified": {}, "board_whitelist": {}}
        self.enterContext(patch.object(legacy, "load_cache", return_value=self.board))
        self.by_id = {}
        for topic in history.TARGETS:
            status, floor = history.expected(topic)
            day = "2026-01-12"
            if topic in history.START_ONLY:
                day = history.STARTS[topic][0]
            stages = [dict(post_number=floor, date=day, status="In-Progress" if
                           topic in history.START_ONLY else "Completion", summary="not public")]
            self.by_id[topic] = dict(topic_id=topic, proposal_date=day if floor == 1 else "2025-01-01",
                stages=stages, current_status=status, actual_completion="" if topic in history.START_ONLY else day,
                start_date=history.STARTS[topic][0] if topic in history.STARTS else "",
                planned_completion="", amount="unchanged", update_schedule=[], manual_update_weekdays={"0": "周二"})
            if status != "Unknown":
                bucket = next(k for k,v in tracking.BUCKET_STATUS.items() if v == status)
                self.board["classified"].setdefault(bucket, []).append({"id": int(topic)})
        self.state = dict(other="x", projects=list(self.by_id.values()) + [dict(topic_id=str(i)) for i in range(60)])
        self.statuses = mcp_timeline.board_statuses()
        self.version = mcp_timeline.snapshot_version(self.state, self.statuses)
        self.raw = json.dumps(self.state, ensure_ascii=False).encode()
        self.path.write_bytes(self.raw)

    def test_public_facts_and_projection_are_independent_of_imported_data(self):
        self.assertEqual(len(history.COMPLETED_BY_TOPIC), 26)
        self.assertEqual(len(set(history.COMPLETED_BY_TOPIC.values())), 15)
        self.assertEqual(sum(len(group)>1 for _, _, group in history.COMPLETED.values()), 6)
        self.assertNotIn("10214", history.COMPLETED_BY_TOPIC)
        self.assertEqual(history.facts("9700", "Completion")["kind"], "立项公示")
        self.assertEqual(history.facts("9731", "Closure")["evidence_url"], history.source("9863", 1))
        self.assertEqual(history.facts("10492", "Rejection")["event_date"], "2026-08-19")
        self.assertEqual(history.facts("10492", "Completion"), {})
        self.assertEqual(history.facts("10385", "Completion")["event_date"], "")
        self.assertEqual(history.facts("10562", "Completion")["event_date"], "")
        row = dict(self.by_id["10212"], historical={"note":"not public", "evidence_url":"javascript:alert()"})
        original = deepcopy(row)
        view = review.preview({"projects":[row]}, self.board)["projects"][0]
        self.assertEqual(view["historical"]["group_id"], "10212")
        self.assertNotIn("javascript", str(view))
        self.assertNotIn("not public", str(mcp_timeline._project(row, "Completion")))
        self.assertNotIn("historical", mcp_timeline._project(row, "Closure"))
        self.assertEqual(row, original)

    def test_exact_change_set_and_rehearsed_undo(self):
        raw = deepcopy(self.state)
        after = job.prepare_history(self.state, self.statuses)
        self.assertEqual(self.state, raw)
        self.assertEqual(after["projects"][-60:], raw["projects"][-60:])
        self.assertEqual(after["other"], "x")
        entries = [event for row in after["projects"] for event in row.get("date_review_log", [])]
        self.assertEqual(len(entries), 86)
        self.assertEqual(sum(e["field"]=="actual_completion" and not e["after"] for e in entries), 76)
        self.assertEqual(sum(e["field"]=="start_date" for e in entries), 7)
        self.assertTrue(all("https://talk.nervos.org/t/" in e["reason"] for e in entries))
        rows = {r["topic_id"]: r for r in after["projects"]}
        for topic in history.TARGETS:
            row = rows[topic]
            for key in ("stages","current_status","amount","manual_update_weekdays","planned_completion"):
                self.assertEqual(row[key], self.by_id[topic][key])
            self.assertEqual(history.check(row, self.statuses.get(topic,"")), "protected")
        for topic, dates in {
                "10098":("2026-04-21","2026-06-25"), "9995":("","2026-07-14"),
                "10212":("","2026-09-17"), "10131":("2026-04-13",""), "10088":("","")}.items():
            row = rows[topic]
            self.assertEqual((row["start_date"],row["actual_completion"]), dates)
            first, last = row["date_review_log"]
            self.assertFalse(review._can_undo(row, first, self.statuses[topic]))
            self.assertTrue(review._can_undo(row, last, self.statuses[topic]))
        with self.assertRaises(ValueError):
            job.prepare_history(after, self.statuses)

    def test_no_partial_apply_or_overwriting_reviewed_fields(self):
        for changes in [dict(date_sources={"actual_completion":{"kind":"manual"}}), dict(date_reviews={"start_date":{}}),
                        dict(import_candidates={"actual_completion":["2026-01-12"]}), dict(date_review_log=[{}]),
                        dict(evidence_complete=True), dict(current_status="Completion"), dict(stages=[]),
                        dict(actual_completion="2026-01-13")]:
            dirty = deepcopy(self.state)
            next(r for r in dirty["projects"] if r.get("topic_id") == "9824").update(changes)
            with self.assertRaises(ValueError):
                job.prepare_history(dirty, self.statuses)
            self.assertEqual(dirty["projects"][0],self.state["projects"][0])
        with self.assertRaises(ValueError):
            job.prepare_history(self.state, {})
        apply = review.apply_decision
        def stray_change(state, *args):
            apply(state, *args)
            state["projects"][0]["amount"] = "unexpected"
        with patch.object(review, "apply_decision", side_effect=stray_change), self.assertRaises(ValueError):
            job.prepare_history(self.state, self.statuses)
        self.assertEqual(self.path.read_bytes(), self.raw)

    @unittest.skipUnless(os.name == "posix", "production volume")
    def test_private_persistent_backup_strict_gate_and_single_write(self):
        flag = "SPARK_TIMELINE_FIX_2372"
        with redirect_stdout(io.StringIO()), patch.object(start.subprocess, "run") as run:
            for env in ({}, {flag:"invalid"}, {flag:self.version,"SPARK_TIMELINE_FIX_2371":"b"*64}):
                start.run_timeline_job(self.path.parent, env, {})
                self.assertNotIn(flag, env)
            run.assert_not_called()
            self.assertEqual(list(self.path.parents[1].iterdir()), [self.path.parent])
            env = {flag:self.version}
            start.run_timeline_job(self.path.parent, env, {"user":33})
            self.assertEqual(env,{})
            self.assertEqual(run.call_args.kwargs["env"], {flag:self.version})
            self.assertEqual(run.call_args.kwargs["input"], self.raw)
            self.assertEqual(run.call_args.kwargs["user"], 33)
        backup, = self.path.parents[1].glob("pre-2.37.2-*.json")
        self.assertEqual(backup.stat().st_mode & 0o777,0o600)
        for saved, version in [(b"{}", self.version),(self.raw,"b"*64)]:
            with self.assertRaises(ValueError):
                job.correct(saved, version, history=True)
        self.assertEqual(self.path.read_bytes(),self.raw)
        with patch.object(os,"replace",wraps=os.replace) as replace:
            job.correct(self.raw, self.version, history=True)
            self.assertEqual(replace.call_count,1)
        updated = self.path.read_bytes()
        self.assertNotEqual(self.raw,updated)
        with self.assertRaises(ValueError):
            start.history_backup(self.path.parent,self.version)
        self.assertEqual(backup.read_bytes(),self.raw)
        self.assertEqual(self.path.read_bytes(),updated)
