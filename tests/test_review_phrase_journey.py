"""Exercise shared review phrase permissions against a real local server."""
import http.cookiejar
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
from spark_web import access_codes
from spark_web.storage import Store


class ReviewPhraseJourneyTests(unittest.TestCase):
    def test_private_shared_and_share_all_phrase_journeys(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(path=root / "fixture.db")
            state = {"meetings": [], "board": {}, "tasks": [], "jobs": [], "templates": {},
                     "characters": [], "links": {}, "knowledge": {}}
            patches = [patch.object(server, "STORE", store), patch.object(server, "TEAM_MODE", True),
                       patch.object(server.legacy, "public_state", return_value=state),
                       patch.object(server.legacy, "timeline", return_value=[]),
                       patch.object(server.project_tracking, "load", return_value={"projects": []}),
                       patch.object(access_codes, "_protect_file", lambda path: None)]
            for item in patches:
                item.start()
            codes = access_codes.issue_batch(
                "https://phrases.trycloudflare.com", store=store,
                secret=server.SESSION_SECRET, root=root)["codes"]
            web_server = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            thread = threading.Thread(target=web_server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{web_server.server_address[1]}"

            def client():
                return urllib.request.build_opener(
                    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

            def call(opener, path, data=None, csrf=None):
                headers = {"Content-Type": "application/json"}
                if csrf:
                    headers["X-CSRF-Token"] = csrf
                request = urllib.request.Request(
                    base + path, data=json.dumps(data).encode() if data is not None else None,
                    headers=headers, method="POST" if data is not None else "GET")
                try:
                    with opener.open(request, timeout=5) as response:
                        return response.status, json.load(response)
                except urllib.error.HTTPError as error:
                    return error.code, json.load(error)

            hanssen, zz = client(), client()
            try:
                self.assertEqual(call(hanssen, "/api/review-phrases")[0], 401)
                status, login = call(hanssen, "/api/login", {"access_code": codes["hanssen"]})
                self.assertEqual(status, 200)
                hanssen_csrf = login["csrf_token"]
                status, login = call(zz, "/api/login", {"access_code": codes["zz_tovarishch"]})
                self.assertEqual(status, 200)
                zz_csrf = login["csrf_token"]

                payload = {"title": "拒绝超范围", "content": "The proposal has been rejected."}
                self.assertEqual(call(hanssen, "/api/review-phrases", payload)[0], 403)
                status, note = call(hanssen, "/api/review-phrases", payload, hanssen_csrf)
                self.assertEqual(status, 200)
                self.assertEqual((note["shared"], note["revision"]), (False, 1))
                self.assertEqual(len(call(hanssen, "/api/review-phrases")[1]["notes"]), 1)
                self.assertEqual(call(zz, "/api/review-phrases")[1]["notes"], [])
                update = {"id": note["id"], "revision": note["revision"],
                          "title": "拒绝超范围", "content": "越权修改"}
                self.assertEqual(call(zz, "/api/review-phrases/update", update, zz_csrf)[0], 403)

                status, shared = call(hanssen, "/api/review-phrases/share",
                                      {"id": note["id"], "revision": 1, "shared": True}, hanssen_csrf)
                self.assertEqual((status, shared["revision"], shared["shared"]), (200, 2, True))
                zz_listing = call(zz, "/api/review-phrases")[1]
                self.assertEqual(zz_listing["notes"][0]["share_scope"], "shared")
                status, edited = call(zz, "/api/review-phrases/update",
                    {"id": note["id"], "revision": 2, "title": "拒绝超范围",
                     "content": "协同维护后的标准句式"}, zz_csrf)
                self.assertEqual((status, edited["revision"], edited["updated_by"]),
                                 (200, 3, "zz_tovarishch"))
                stale = {"id": note["id"], "revision": 2,
                         "title": "拒绝超范围", "content": "旧版本"}
                self.assertEqual(call(hanssen, "/api/review-phrases/update", stale, hanssen_csrf)[0], 409)

                status, second = call(hanssen, "/api/review-phrases",
                                      {"title": "个人备用", "content": "private"}, hanssen_csrf)
                self.assertEqual(status, 200)
                status, share_all = call(hanssen, "/api/review-phrases/share-all",
                                         {"share_all": True}, hanssen_csrf)
                self.assertEqual((status, share_all), (200, {"ok": True, "share_all": True}))
                visible = {item["id"]: item for item in call(zz, "/api/review-phrases")[1]["notes"]}
                self.assertEqual(visible[second["id"]]["share_scope"], "share_all")
                status, share_all = call(hanssen, "/api/review-phrases/share-all",
                                         {"share_all": False}, hanssen_csrf)
                self.assertEqual((status, share_all), (200, {"ok": True, "share_all": False}))
                visible = call(zz, "/api/review-phrases")[1]["notes"]
                self.assertEqual([item["id"] for item in visible], [note["id"]])

                self.assertEqual(call(zz, "/api/review-phrases/delete",
                                      {"id": note["id"]}, zz_csrf)[0], 403)
                status, deleted = call(hanssen, "/api/review-phrases/delete",
                                       {"id": note["id"]}, hanssen_csrf)
                self.assertEqual((status, deleted), (200, {"ok": True, "id": note["id"]}))
                self.assertEqual(call(zz, "/api/review-phrases")[1]["notes"], [])
                self.assertEqual([item["id"] for item in call(hanssen, "/api/review-phrases")[1]["notes"]],
                                 [second["id"]])
                event = store.audit_events(1)[0]
                self.assertEqual((event["actor"], event["action"], event["target"]),
                                 ("hanssen", "review_phrase_note_deleted", str(note["id"])))
            finally:
                web_server.shutdown()
                web_server.server_close()
                thread.join(timeout=3)
                for item in reversed(patches):
                    item.stop()


if __name__ == "__main__":
    unittest.main()
