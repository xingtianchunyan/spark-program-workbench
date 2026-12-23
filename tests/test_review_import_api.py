from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import spark_web.server as server
from spark_web.storage import Store


class ReviewImportApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(path=Path(self.tmp.name) / "fixture.db")
        self.tokens = {"operator": "operator-session", "viewer": "viewer-session"}
        self.csrf = {"operator": "operator-csrf", "viewer": "viewer-csrf"}
        with self.store.transaction() as db:
            for username, role in (("operator", "operator"), ("viewer", "viewer")):
                db.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                           (username, self.store.hash_password("unused"), role,
                            "xingtianchunyan" if role == "operator" else "hanssen",
                            1, server.utcnow()))
                db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                           (server._team_token_hash(self.tokens[username]), username,
                            self.csrf[username], "9999-01-01T00:00:00+00:00", server.utcnow()))
        self.patches = [
            patch.object(server, "STORE", self.store),
            patch.object(server, "TEAM_MODE", True),
            patch.object(server.legacy, "fetch_topic", side_effect=AssertionError("Talk must not be called")),
            patch.object(server, "fetch_topic", side_effect=AssertionError("Talk must not be called")),
            patch.object(server.legacy, "ai_settings", side_effect=AssertionError("AI must not be called")),
            patch.object(server, "tracker_module", side_effect=AssertionError("AI tracker must not be called")),
        ]
        for item in self.patches:
            item.start()
        self.web_server = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.web_server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.web_server.server_address[1]}"

    def tearDown(self):
        self.web_server.shutdown()
        self.web_server.server_close()
        self.thread.join(timeout=3)
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def call(self, path, payload=None, *, user="operator", authenticated=True, csrf=True):
        headers = {"Content-Type": "application/json"}
        if authenticated:
            headers["Cookie"] = f"spark_session={self.tokens[user]}"
        if csrf is True:
            headers["X-CSRF-Token"] = self.csrf[user]
        elif isinstance(csrf, str):
            headers["X-CSRF-Token"] = csrf
        request = urllib.request.Request(
            self.base + path, data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            headers=headers, method="POST" if payload is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_parse_requires_authentication_and_csrf(self):
        payload = {"text": "链接：701\n正文：Body"}
        self.assertEqual(self.call("/api/drafts/parse", payload, authenticated=False)[0], 403)
        self.assertEqual(self.call("/api/drafts/parse", payload, csrf=False)[0], 403)
        self.assertEqual(self.call("/api/drafts/parse", payload, csrf="wrong")[0], 403)

    def test_parse_rejects_viewers(self):
        status, result = self.call(
            "/api/drafts/parse", {"text": "链接：701\n正文：Body"}, user="viewer")
        self.assertEqual(status, 403)
        self.assertIn("只读", result["error"])

    def test_parse_rejects_empty_non_text_and_oversized_input(self):
        for text in ("", "   ", None, 123):
            with self.subTest(text=text):
                self.assertEqual(self.call("/api/drafts/parse", {"text": text})[0], 400)
        status, result = self.call("/api/drafts/parse", {"text": "x" * 200_001})
        self.assertEqual(status, 400)
        self.assertIn("200000", result["error"])

    def test_parse_returns_preview_without_writing_or_sensitive_audit(self):
        raw = "标题：UNIQUE_PRIVATE_TITLE\n链接：/t/demo/701\n正文：UNIQUE_PRIVATE_BODY\n---\n链接：702\n正文：Second"
        status, result = self.call("/api/drafts/parse", {"text": raw})

        self.assertEqual(status, 200, result)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["valid"], 2)
        self.assertEqual(result["items"][0]["title"], "UNIQUE_PRIVATE_TITLE")
        self.assertEqual(result["items"][0]["topic_url"], "https://talk.nervos.org/t/701")
        self.assertEqual(self.store.review_drafts(), [])
        events = self.store.query("SELECT action,details_json FROM audit_events ORDER BY id")
        parsed = [row for row in events if row["action"] == "review_drafts_parsed"]
        self.assertEqual(len(parsed), 1)
        details = json.loads(parsed[0]["details_json"])
        self.assertEqual(details, {"total": 2, "valid": 2})
        self.assertNotIn("UNIQUE_PRIVATE_TITLE", parsed[0]["details_json"])
        self.assertNotIn("UNIQUE_PRIVATE_BODY", parsed[0]["details_json"])

    def test_parse_uses_selected_meeting_main_post_associations(self):
        raw = (
            "## In-Progress\n\n### 1. MeterNet\n\nMeterNet reply body\n\n"
            "## Submitted\n\n### 20. FiberVPN\n\nFiberVPN reply body"
        )
        meeting = {
            "id": "minutes-1",
            "resolutions": [
                {"project": "MeterNet", "main_post_url": "https://talk.nervos.org/t/meternet/11041"},
                {"project": "Fiber VPN", "main_post_url": "https://talk.nervos.org/t/fibervpn/11300"},
            ],
        }
        with patch.object(server.legacy, "load_data", return_value={"meetings": [meeting]}):
            status, result = self.call(
                "/api/drafts/parse", {"text": raw, "meeting_id": "minutes-1"})

        self.assertEqual(status, 200, result)
        self.assertEqual(result["valid"], 2)
        self.assertEqual(
            [row["topic_url"] for row in result["items"]],
            ["https://talk.nervos.org/t/11041", "https://talk.nervos.org/t/11300"],
        )
        self.assertEqual(
            [row["content"] for row in result["items"]],
            ["MeterNet reply body", "FiberVPN reply body"],
        )
        self.assertEqual(self.store.review_drafts(), [])

    def test_attach_to_original_week_and_check_source_revision(self):
        resolution = dict(project="MeterNet", decision="拒绝", main_post_url="https://talk.nervos.org/t/11041")
        meeting = dict(id="old", date="2026-12-15", resolutions=[resolution])
        with patch.object(server.legacy, "load_data", return_value={"meetings": [meeting]}), \
                patch.object(server.legacy, "load_cache", return_value={}), \
                patch.object(server.project_tracking, "load", return_value={}):
            status, queue = self.call("/api/drafts?work=1")
            self.assertEqual(status, 200, queue)
            source, = queue["undrafted"]
            self.assertEqual(source["week"], "2026-12-09")
            data = dict(source=source, topic_id="11041", content="Your application was declined.")
            self.assertEqual(self.call("/api/drafts", dict(data, topic_id="11042"))[0], 409)
            self.assertEqual(self.call("/api/drafts", dict(data, source=dict(source, revision="old")))[0], 409)
            status, saved = self.call("/api/drafts", data)
            self.assertEqual(status, 200, saved)
            draft = self.store.review_document(saved["id"], "operator")
            self.assertEqual(draft["reply_week"], source["week"])
            self.assertEqual(draft["basis"]["resolution"]["decision"], "拒绝")
            self.assertEqual(self.call("/api/drafts", data)[0], 409)
            queue = self.call("/api/drafts?work=1")[1]
            self.assertEqual(queue["undrafted"], [])
            self.assertEqual(queue["drafts"][0]["publish_stage"], "待我审阅")
            resolution["decision"] = "待定"
            queue = self.call("/api/drafts?work=1")[1]
            self.assertEqual(queue["drafts"][0]["publish_stage"], "依据变化待复核")

    def test_plan_is_operator_only_and_cannot_overwrite_another_tab(self):
        did = self.store.save_review_draft("701", "Alpha", "", "", "draft")
        doc = self.store.review_document(did, "operator")
        payload = dict(id=did, revision=doc["revision"], previous="", publish_on="2026-12-17")
        path = "/api/drafts/plan"
        self.assertEqual(self.call(path, payload, user="viewer")[0], 403)
        self.assertEqual(self.call(path, payload, csrf=False)[0], 403)
        self.assertEqual(self.call(path, dict(payload, publish_on="2026-02-30"))[0], 400)
        self.assertEqual(self.call(path, payload)[0], 200)
        self.assertEqual(self.call(path, payload)[0], 409)
        self.store.mark_review_draft(did, "operator")
        with patch("spark_web.publication_work.today", return_value="2026-12-18"):
            pending = self.call("/api/drafts?status=pending")[1]
            self.assertEqual(pending["drafts"], [])
            self.assertEqual(pending["publication_due"], 1)
        self.assertEqual(self.call(path, dict(payload, previous="2026-12-17", publish_on=""))[0], 200)
        self.assertIsNone(self.store.review_document(did)["publish_on"])

    def test_manual_http_save_always_creates_a_new_draft(self):
        payload = {"topic_url": "https://talk.nervos.org/t/703", "title": "First", "content": "original"}
        first_status, first = self.call("/api/drafts", payload)
        second_status, second = self.call(
            "/api/drafts", {**payload, "title": "Second", "content": "new manual draft"})

        self.assertEqual((first_status, second_status), (200, 200))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.store.review_document(first["id"])["draft_content"], "original")
        self.assertEqual(self.store.review_document(second["id"])["draft_content"], "new manual draft")

    def test_single_and_batch_resolve_the_same_short_floor_link(self):
        link = "https://talk.nervos.org/t/703/15"
        status, preview = self.call("/api/drafts/parse", {"text": f"链接：{link}\n正文：Body"})
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["items"][0]["topic_url"], "https://talk.nervos.org/t/703")
        status, saved = self.call("/api/drafts", {"topic_url": link, "content": "Body"})
        self.assertEqual(status, 200, saved)
        self.assertEqual(self.store.review_document(saved["id"])["topic_id"], "703")
        board = {"all_posts": {"direct": [{"id": 703, "tags": ["In-Progress"]}]}}
        with patch.object(server.legacy, "load_cache", return_value=board):
            status, queue = self.call("/api/drafts?status=pending")
        self.assertEqual(status, 200, queue)
        self.assertEqual(queue["drafts"][0]["reply_category"]["id"], "in_progress")
        self.assertEqual(queue["drafts"][0]["topic_bucket"], "in_progress")

    def test_queue_uses_original_talk_tags_and_only_known_untagged_posts_are_pre_review(self):
        titles = ("Running", "Pending", "Untagged", "Submitted", "Unknown", "Saved tags", "Manual board row",
                  "Unrelated label", "Conflicting tags")
        for topic_id, title in enumerate(titles, 701):
            basis = {"resolution": {"decision": "待定"}}
            if title == "Saved tags":
                basis["current_tags"] = ["in-progress"]
            self.store.save_review_draft(str(topic_id), title, "", "Pending (待定通知)", "Body", basis=basis)

        manual = {"id": 707, "tags": []}
        board = {"all_posts": {"direct": [
            {"id": 701, "tags": [{"slug": "in-progress"}, "Spark-Program"]},
            {"id": 702, "tags": ["Pending"]}, {"id": 703, "tags": []},
            {"id": 704, "tags": ["submitted"]}, {"id": 705},
            {"id": 708, "tags": ["Spark-Program"]}, {"id": 709, "tags": ["Pending", "In-Progress"]},
        ], "manual": [manual]}, "classified": {"pending": [
            {"id": 701, "tags": ["Pending"]}, manual,
        ]}}
        with patch.object(server.legacy, "load_cache", return_value=board):
            status, queue = self.call("/api/drafts?status=pending")

        self.assertEqual(status, 200)
        self.assertEqual({draft["title"]: draft["topic_bucket"] for draft in queue["drafts"]}, {
            "Running": "in_progress", "Pending": "pending", "Untagged": "pre_review", "Submitted": "",
            "Unknown": "", "Saved tags": "in_progress", "Manual board row": "", "Unrelated label": "",
            "Conflicting tags": "",
        })


if __name__ == "__main__":
    unittest.main()
