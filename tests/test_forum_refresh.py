"""No external requests. The HTTP exercises use the local workbench on an ephemeral port."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch
from urllib import parse, request

from spark_web import forum_refresh, legacy, server, storage


def scan(*ids, errors=()):
    rows = [dict(id=n, title=f"Title {n}", posts_count=1, url=f"https://talk.nervos.org/t/{n}") for n in ids]
    return dict(errors=list(errors), classified=dict(pending=rows, in_progress=[], completion=[], closure=[],
                                                     spark_program={}), all_posts={"Pending": rows})


class SharedRefresh(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = root / "board.json"
        self.enterContext(patch.multiple(legacy, CACHE_PATH=self.cache, DATA_PATH=root / "tasks.json",
                                         ai_credentials=lambda: ("", "", "")))
        self.enterContext(patch.object(storage, "DATA_PATH", root / "tasks.json"))
        self.store = storage.Store(root / "test.db")
        self.tracker = Mock()
        self.fetch = self.tracker.fetch_nervos_talk_projects
        self.enterContext(patch.multiple(server, STORE=self.store, TEAM_MODE=False, WALLET_ONLY_LOGIN=False,
                                        CLIENTS={}, NOTION_TOKEN="", AUTO_NOTION=False,
                                        tracker_module=lambda: self.tracker))

    def test_parallel_http_timeline_board_and_timer_share_one_scan_and_do_not_wait(self):
        legacy.save_cache(scan(11))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def api(path, *, post=True):
            url = f"http://127.0.0.1:{httpd.server_port}/api/" + path
            with request.urlopen(url, data=b"{}" if post else None, timeout=6) as response:
                self.assertEqual(response.status, 200)
                return json.load(response)

        for name, route, other in [("timeline", "timeline/refresh", "refresh"),
                                   ("manual", "refresh", "timeline/refresh")]:
            entered, release = Event(), Event()

            def blocked():
                entered.set()
                if not release.wait(8):
                    raise TimeoutError()
                return scan(12)

            self.fetch.reset_mock()
            self.fetch.side_effect = blocked
            before = legacy.timeline(legacy.load_cache())
            with ThreadPoolExecutor(max_workers=1) as pool:
                owner = pool.submit(api, route)
                try:
                    self.assertTrue(entered.wait(5))
                    status = api("refresh/status", post=False)["refresh_status"]
                    self.assertTrue(status["running"])
                    self.assertEqual(status["source"], name)
                    self.assertEqual(status["schedule"]["reason"], "busy")
                    for response in [api(other), api(route), server.refresh_board("scheduler", scheduled=True)]:
                        self.assertEqual(response["status"], "busy")
                        self.assertFalse(response["snapshot_updated"])
                        self.assertEqual(response["timeline"], before)
                        self.assertEqual(response["refresh_status"]["started_at"], status["started_at"])
                finally:
                    release.set()
                done = owner.result(timeout=8)
            self.fetch.assert_called_once()
            self.assertEqual(done["status"], "ok")
            self.assertFalse(done["refresh_status"]["running"])
            self.assertTrue(done["snapshot_updated"])
            self.assertEqual(legacy.timeline(legacy.load_cache())[0]["id"], 12)

    def test_partial_failed_malformed_scans_keep_snapshot_and_skip_all_sync_and_classification(self):
        self.fetch.return_value = scan(11, 12)
        first = server.refresh_board(timeline_only=True)
        original = self.cache.read_bytes()
        success = first["refresh_status"]["last_success_at"]
        self.assertTrue(success)
        for timeline in (True, False):
            for failure, reason in [(scan(15, errors=["category: timeout"]), "partial"),
                                    (TimeoutError("private text"), "failed"),
                                    (scan(None), "failed"),
                                    ({"classified": None}, "failed"), (scan(), "failed")]:
                self.fetch.side_effect = [failure]
                with patch.object(server, "_classify_board") as classify, patch.object(server, "_sync_board") as sync:
                    result = server.refresh_board(timeline_only=timeline)
                if reason == "partial":
                    classify.assert_not_called()
                sync.assert_not_called()
                self.assertEqual(result["status"], reason)
                self.assertFalse(result["snapshot_updated"])
                self.assertEqual(self.cache.read_bytes(), original)
                self.assertEqual([row["id"] for row in result["timeline"]], [11, 12])
                status = server.refresh_status()
                self.assertEqual(status["last_status"], reason)
                self.assertEqual(status["last_success_at"], success)
                self.assertTrue(status["last_error"] and status["last_failure_at"])
                self.assertNotIn("private text", json.dumps(status))
        self.assertIsNone(self.store.get_meta("board_seeded_v1"))
        self.assertFalse(self.store.query("SELECT * FROM sync_jobs"))
        self.assertFalse(self.store.query("SELECT * FROM tasks"))
        with patch.object(server, "STORE", storage.Store(self.store.path)):
            self.assertEqual(server.refresh_status()["last_failure_at"], status["last_failure_at"])

    def test_first_failure_has_no_snapshot_then_write_failure_releases_owner(self):
        self.fetch.side_effect = [scan(9, errors=["tag error"]), scan(9), scan(12), scan(14)]
        result = server.refresh_board()
        self.assertFalse(result["refresh_status"]["has_snapshot"])
        self.assertFalse(self.cache.exists())
        self.assertEqual(result["timeline"], [])
        server.refresh_board(timeline_only=True)
        original = self.cache.read_bytes()
        with patch.object(legacy, "save_cache", side_effect=OSError("disk full")), \
                patch.object(server, "_sync_board") as sync:
            result = server.refresh_board()
        self.assertEqual(result["status"], "failed")
        sync.assert_not_called()
        self.assertEqual(original, self.cache.read_bytes())
        self.assertEqual(server.refresh_board()["status"], "ok")
        self.assertEqual(legacy.timeline(legacy.load_cache())[0]["id"], 14)

    def test_claim_remains_held_through_sync_and_known_topic_refresh_observes_it(self):
        self.fetch.return_value = scan(21)

        def during_sync(*args):
            self.assertTrue(server.refresh_status()["running"])
            self.assertEqual(server.refresh_board(timeline_only=True)["status"], "busy")
            with patch.object(legacy, "_refresh_known_posts") as known:
                self.assertEqual(legacy.meeting_items_refresh()["status"], "busy")
                known.assert_not_called()
        with patch.object(server, "_sync_board", side_effect=during_sync):
            self.assertEqual(server.refresh_board()["status"], "ok")
        self.fetch.assert_called_once()
        with patch.object(legacy, "_refresh_known_posts", return_value={"items": {}}):
            legacy.meeting_items_refresh(on_ready=lambda _: self.assertEqual(server.refresh_board()["status"], "busy"))
        self.assertFalse(server.refresh_status()["running"])
        self.fetch.assert_called_once()

    def test_successful_snapshot_with_sync_failure_has_separate_status_and_no_secret_data(self):
        self.fetch.return_value = scan(20)
        with patch.object(server, "_sync_board", side_effect=RuntimeError("credential")):
            result = server.refresh_board()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["snapshot_updated"])
        self.assertEqual(legacy.timeline(legacy.load_cache())[0]["id"], 20)
        status = server.refresh_status()
        self.assertTrue(status["last_failure_at"] and status["last_success_at"])
        self.assertNotIn("credential", json.dumps(status))

    def test_whitelist_edits_and_manual_additions_are_merged_before_publication(self):
        def fetch():
            legacy.add_whitelist([17, 18], "submitted")
            cache = scan(17)
            cache["all_posts"]["manual"] = [dict(id=18, title="manual")]
            legacy.save_cache(cache)
            return scan(17)
        self.fetch.side_effect = fetch
        result = server.refresh_board(timeline_only=True)
        self.assertEqual(result["status"], "ok")
        board = legacy.load_cache()
        self.assertEqual(board["classified"]["pending"], [])
        self.assertEqual({p["id"] for p in board["classified"]["submitted"]}, {17, 18})

    def test_timer_checks_beijing_hours_recent_heartbeat_and_gap_even_on_restart(self):
        def when(hour, minute=0, *, last="", online=True):
            now = datetime(2026, 1, 7, hour, minute, tzinfo=forum_refresh.BEIJING)
            return forum_refresh.schedule(last, online, False, now=now)
        self.assertEqual(when(7, 59)["reason"], "outside_hours")
        self.assertEqual(when(8)["reason"], "ready")
        self.assertTrue(when(19, 59)["eligible"])
        self.assertFalse(when(20)["eligible"])
        self.assertEqual(when(10, online=False)["reason"], "no_client")
        self.assertEqual(when(9, last="2026-01-07T00:00:00Z")["reason"], "cooldown")
        self.assertTrue(when(10, last="2026-01-07T00:00:00Z")["eligible"])
        self.assertEqual(when(19, last="2026-01-07T18:30:00+08:00")["next_eligible_at"],
                         "2026-01-08T08:00:00+08:00")
        with patch.object(server.time, "monotonic", return_value=200):
            server.CLIENTS["stale"] = 50
            self.assertFalse(server.refresh_status()["schedule"]["client_online"])
            self.assertEqual(server.refresh_board("scheduler", scheduled=True)["status"], "skipped")
            self.fetch.assert_not_called()
            server.CLIENTS["live"] = 195
            self.assertTrue(server.refresh_status()["schedule"]["client_online"])
        self.fetch.return_value = scan(12)
        server.refresh_board(timeline_only=True)
        self.assertNotIn("last_full_at", forum_refresh.history(self.store))
        self.fetch.side_effect = TimeoutError()
        server.refresh_board("scheduler")
        with patch.object(server, "STORE", storage.Store(self.store.path)):
            self.assertTrue(forum_refresh.history(server.STORE)["last_full_at"])


class ForumPagination(unittest.TestCase):
    def setUp(self):
        self.tracker = legacy.tracker_module()
        self.enterContext(patch.multiple(self.tracker, TALK_TAGS=["Spark-Program"], TALK_PAGE_SIZE=2))
        self.open = self.enterContext(patch.object(self.tracker.urllib.request, "urlopen",
                                                  side_effect=AssertionError("unexpected external request")))

    def test_fourth_page_of_both_sources_and_short_page_with_continuation(self):
        pages = []

        def fixture(path):
            if path.startswith("/categories"):
                sub = dict(name="Spark Program", slug="spark", id=42)
                return {"category_list": {"categories": [{"subcategory_list": [sub]}]}}
            route, query = path.split("?")
            page = int(parse.parse_qs(query)["page"][0])
            pages.append((route, page))
            start = page * 2 + (1 if route.startswith("/tag/") else 8)
            topics = [dict(id=start, title="Test", tags=["Pending"])]
            if page < 3:
                return {"topic_list": dict(topics=topics, more_topics_url=f"/next?page={page+1}")}
            return {"topic_list": dict(topics=topics)}

        with patch.object(self.tracker, "_talk_json", side_effect=fixture):
            result = self.tracker.fetch_nervos_talk_projects()
        self.assertFalse(result["errors"])
        self.assertEqual(pages, [(route, p) for route in ("/tag/Spark-Program.json", "/c/spark/42.json")
                                 for p in range(4)])
        self.assertEqual([p["id"] for p in result["classified"]["pending"]], [8, 10, 12, 14])
        self.open.assert_not_called()

    def test_full_page_continues_without_hint_distinct_ids_dedup_and_merge(self):
        def fixture(path):
            page = int(parse.parse_qs(parse.urlsplit(path).query)["page"][0])
            ids = [[1, 2], [2, 3], []][page]
            tags = ["Pending"] if path.startswith("/c/") else ["Spark-Program"]
            return {"topic_list": {"topics": [dict(id=n, title="Synthetic", tags=tags, posts_count=4,
                                                    highest_post_number=9 if path.startswith("/c/") else 6) for n in ids]}}
        with patch.object(self.tracker, "get_spark_program_category_info", return_value=("spark", 1)), \
                patch.object(self.tracker, "_talk_json", side_effect=fixture):
            result = self.tracker.fetch_nervos_talk_projects()
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["all_posts"]["Spark-Program"]), 3)
        self.assertEqual(len(result["classified"]["pending"]), 3)
        self.assertEqual({p["highest_post_number"] for p in result["classified"]["pending"]}, {9})

    def test_exhaustion_repeats_missing_category_and_invalid_pages_are_incomplete(self):
        with patch.object(self.tracker, "get_spark_program_category_info", return_value=(None, None)), \
                patch.object(self.tracker, "TALK_PAGE_LIMIT", 2):
            for pages, snippet in [
                ([dict(topics=[{"id": 1}, {"id": 2}]), dict(topics=[{"id": 3}, {"id": 4}])], "分页上限"),
                ([dict(topics=[{"id": 1}, {"id": 2}])] * 2, "分页重复"),
                ([dict(topics=[{"id": 1}], more_topics_url="/next?page=8")], "分页序号"),
                ([dict(topics=[{}])], "编号"),
                ([dict(missing=True)], "缺少帖子列表"),
            ]:
                with self.subTest(snippet=snippet), patch.object(self.tracker, "_talk_json",
                        side_effect=[{"topic_list": page} for page in pages]):
                    result = self.tracker.fetch_nervos_talk_projects()
                self.assertTrue(any(snippet in error for error in result["errors"]), result)
                self.assertTrue(any("分区" in error for error in result["errors"]))
