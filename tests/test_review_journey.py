"""Walk through two members' independent review journeys against a real local server."""
import hashlib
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
import test_unified_minutes_ui as ui
from spark_web import access_codes
from spark_web.storage import Store


class ReviewJourneyTests(unittest.TestCase):
    def open_workbench(self):
        self.addCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()
        workbench = ui.WeeklyPage()
        self.addCleanup(workbench.doCleanups)
        workbench.setUp()
        self.addCleanup(workbench.tearDown)
        return workbench

    def test_stale_delete_keeps_unsaved_text_and_requires_a_new_confirmation(self):
        workbench = self.open_workbench()
        store, page = workbench.fixture.store, workbench.page
        # Reply numbers are per topic and week, independent of the database id.
        previous = store.save_review_draft("102", "Other", "", "Reply", "Other")
        store.delete_review_draft(previous, store.review_document(previous)["round_token"])
        draft_id = store.save_review_draft("101", "Example", "", "Reply", "Original")
        address = f"{workbench.base}/api/drafts/{draft_id}"
        original = store.review_document(draft_id)
        page.click('#nav [data-section=reply]')
        page.locator('.nav-item[data-view="review"]').click()
        page.locator("#reviewEditMode").click()
        editor, delete = page.locator("#reviewDraft"), page.locator("#reviewDelete")
        editor.fill("Unsaved local text")
        page.once("dialog", lambda dialog: dialog.dismiss())
        delete.click()
        self.assertEqual(editor.input_value(), "Unsaved local text")
        self.assertEqual(store.review_document(draft_id), original)
        annotated = store.comment_on_review_draft(draft_id, original["revision"], 0, 4, "Check", "reader")
        page.once("dialog", lambda dialog: dialog.accept())
        with page.expect_response(address) as refused:
            delete.click()
        self.assertEqual(refused.value.status, 409)
        self.assertEqual(refused.value.request.headers.get("if-match"), json.dumps(original["round_token"]))
        self.assertIsNone(refused.value.request.post_data)
        page.locator("#reviewEditStatus", has_text="请刷新后再移入回收站").wait_for()
        self.assertEqual(editor.input_value(), "Unsaved local text")
        self.assertEqual(store.review_document(draft_id)["round_token"], annotated["round_token"])
        self.assertFalse(store.query("SELECT * FROM audit_events WHERE action='review_draft_archived' AND target=?",
                                     (str(draft_id),)))

        # Reopen explicitly, then confirm deletion of the version that includes both records.
        approved = store.set_review_approval(draft_id, "peer", annotated["revision"], True,
                                             round_token=annotated["round_token"])
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#reviewPendingTab").click()
        page.locator("#reviewComments", has_text="Check").wait_for()
        warnings = []

        def confirm(dialog):
            warnings.append(dialog.message)
            dialog.accept()

        page.once("dialog", confirm)
        with page.expect_response(address) as removed:
            delete.click()
        self.assertNotEqual(approved["reply_number"], draft_id)
        self.assertIn(f"回复 #{approved['reply_number']}", warnings[0])
        self.assertIn("本轮有 1 条批注，1 人已同意当前措辞", warnings[0])
        self.assertEqual(removed.value.status, 200)
        self.assertEqual(removed.value.request.headers.get("if-match"), json.dumps(approved["round_token"]))
        page.locator("#reviewEmpty").wait_for()
        self.assertIsNone(store.review_draft(draft_id))
        self.assertIn(draft_id, [item["draft_id"] for item in store.archived_review_drafts()])

    def test_published_draft_in_stale_pending_queue_hides_delete(self):
        workbench = self.open_workbench()
        store, page = workbench.fixture.store, workbench.page
        draft_id = store.save_review_draft("101", "Example", "", "Reply", "Text")
        page.click('#nav [data-section=reply]')
        page.locator('.nav-item[data-view="review"]').click()
        page.locator("#reviewDelete").wait_for()
        reviewed = store.mark_review_draft(draft_id, "operator")
        store.set_draft_publication(draft_id, reviewed["revision"], "operator",
                                    dict(id=123, post_number=2, url="https://talk.nervos.org/t/101/2"))
        page.locator("#reviewPendingTab").click()
        # A stale pending list must reject a detail that has moved to the published queue.
        page.locator("#reviewEditStatus", has_text="草稿或审阅状态已变化").wait_for()
        self.assertTrue(page.locator("#reviewDelete").is_hidden())
        page.locator('.nav-item[data-view="review"]').click()
        page.locator("#reviewEmpty").wait_for()
        page.locator('[data-review-queue="published"]').click()
        page.locator("#reviewPublishedLink:not([hidden])").wait_for(state="attached")
        self.assertTrue(page.locator("#reviewDelete").is_hidden())

    def test_delete_distinguishes_uncertain_results_from_a_failed_queue_refresh(self):
        workbench = self.open_workbench()
        store, page = workbench.fixture.store, workbench.page

        def drop_reply(route):
            route.fetch()
            route.abort()

        def timeout(route):
            route.fetch()
            route.fulfill(status=504, json={})

        for failure, intercept in (
                ("network", drop_reply), ("gateway", timeout),
                ("queue", lambda route: route.abort()),
                ("html", lambda route: route.fulfill(content_type="text/html", body="<html>Login</html>"))):
            with self.subTest(failure=failure):
                draft_id = store.save_review_draft("101", failure, "", "Reply", "Text")
                page.click('#nav [data-section=reply]')
                page.locator('.nav-item[data-view="review"]').click()
                page.locator("#reviewEditMode").click()
                editor = page.locator("#reviewDraft")
                editor.fill("Unsaved text")
                path = "drafts?work=1" if failure == "queue" else f"drafts/{draft_id}"
                page.route(f"{workbench.base}/api/{path}", intercept, times=1)
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#reviewDelete").click()
                message = "已移入回收站，队列刷新失败" if failure == "queue" else "可能已移入回收站"
                page.locator("#reviewEditStatus", has_text=message).wait_for()
                self.assertEqual(editor.input_value(), "Unsaved text")
                self.assertEqual(store.review_draft(draft_id) is not None, failure == "html")
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#reviewClose").click()

    def test_two_members_review_comment_endorse_and_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(path=root / "fixture.db")
            draft_id = store.save_review_draft("123", "Alpha", "https://talk.nervos.org/t/alpha/123",
                                               "通过", "拟回复正文")
            with store.transaction() as db:
                db.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                           ("publisher", store.hash_password("local-fixture"), "operator", "xingtianchunyan",
                            1, server.utcnow()))
                db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                           (hashlib.sha256(b"old-fixture-token").hexdigest(), "publisher", "old-csrf",
                            "9999-01-01", server.utcnow()))
            state = {"meetings": [], "board": {}, "tasks": [], "jobs": [], "templates": {},
                     "characters": [], "links": {}, "knowledge": {}}
            patches = [patch.object(server, "STORE", store), patch.object(server, "TEAM_MODE", True),
                       patch.object(server.legacy, "public_state", return_value=state),
                       patch.object(server.legacy, "timeline", return_value=[]),
                       patch.object(server.project_tracking, "load", return_value={"projects": []}),
                       patch.object(server, "_topic_text_cached", return_value={"posts": [
                           {"post_number": 1, "username": "author", "text": "Alpha 项目提案内容"}]}),
                       patch.object(access_codes, "_protect_file", lambda path: None)]
            for p in patches:
                p.start()
            codes = access_codes.issue_batch(
                "https://review.trycloudflare.com", store=store,
                secret=server.SESSION_SECRET, root=root,
            )["codes"]
            web_server = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            thread = threading.Thread(target=web_server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{web_server.server_address[1]}"

            def client():
                return urllib.request.build_opener(
                    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

            def call(opener, path, data=None, csrf=None, cookie=None, method=None, version=None):
                headers = {"Content-Type": "application/json"}
                if version:
                    headers["If-Match"] = json.dumps(version)
                if csrf:
                    headers["X-CSRF-Token"] = csrf
                if cookie:
                    headers["Cookie"] = cookie
                request = urllib.request.Request(
                    base + path, data=json.dumps(data).encode() if data is not None else None,
                    headers=headers, method=method or ("POST" if data is not None else "GET"))
                try:
                    with opener.open(request, timeout=5) as response:
                        return response.status, json.load(response)
                except urllib.error.HTTPError as error:
                    return error.code, json.load(error)

            hanssen = client()
            zz = client()
            try:
                self.assertEqual(call(hanssen, "/api/login/auto", {})[0], 403)
                self.assertEqual(call(hanssen, "/api/drafts?status=pending")[0], 401)
                self.assertEqual(call(hanssen, "/api/drafts?status=pending",
                                      cookie="spark_session=old-fixture-token")[0], 401)
                self.assertEqual(call(hanssen, "/api/login", {"access_code": "wrong"})[0], 403)
                self.assertEqual(call(hanssen, "/api/login",
                                      {"username": "Hanssen", "password": "fixture-pass"})[0], 403)
                status, hanssen_login = call(hanssen, "/api/login", {"access_code": codes["hanssen"]})
                self.assertEqual(status, 200)
                hanssen_csrf = hanssen_login["csrf_token"]
                self.assertEqual(call(hanssen, "/api/login", {"access_code": codes["hanssen"]})[0], 403)
                status, home = call(hanssen, "/api/workbench")
                self.assertEqual(status, 200)
                self.assertEqual((home["session"]["username"], home["session"]["role"]),
                                 ("hanssen", "viewer"))
                listing = call(hanssen, "/api/drafts?status=pending")[1]
                self.assertEqual(listing["drafts"][0]["id"], draft_id)
                status, draft = call(hanssen, f"/api/drafts/item?id={draft_id}&proposal=0")
                self.assertEqual(status, 200)
                self.assertNotIn("proposal", draft)
                server._topic_text_cached.assert_not_called()

                edit = {"id": draft_id, "revision": draft["revision"], "content": "🚀更新回复"}
                self.assertEqual(call(hanssen, "/api/drafts/edit", edit)[0], 403)
                status, edited = call(hanssen, "/api/drafts/edit", edit, hanssen_csrf)
                self.assertEqual(status, 200)
                self.assertEqual(call(hanssen, "/api/drafts/edit", edit, hanssen_csrf)[0], 409)
                status, annotated = call(hanssen, "/api/drafts/comment",
                    {"id": draft_id, "revision": edited["revision"],
                     "start": 1, "end": 3, "body": "核对措辞"}, hanssen_csrf)
                self.assertEqual(status, 200)
                comment_id = annotated["comments"][0]["id"]
                self.assertEqual((annotated["comments"][0]["quote"], annotated["comments"][0]["author"]),
                                 ("更新", "hanssen"))
                update = {"id": draft_id, "comment_id": comment_id,
                          "revision": edited["revision"], "round_token": annotated["round_token"],
                          "body": "修改后的批注"}
                self.assertEqual(call(hanssen, "/api/drafts/comment/update", update)[0], 403)
                status, updated = call(hanssen, "/api/drafts/comment/update", update, hanssen_csrf)
                self.assertEqual(status, 200)
                self.assertEqual(updated["comments"][0]["updated_by"], "hanssen")
                self.assertEqual(updated["revision"], annotated["revision"])
                self.assertNotEqual(updated["round_token"], annotated["round_token"])
                for token in (None, annotated["round_token"]):
                    stale = dict(update, body="来自旧页面", round_token=token)
                    for action in ("update", "delete"):
                        self.assertEqual(call(hanssen, "/api/drafts/comment/"+action, stale, hanssen_csrf)[0], 409)
                status, detail = call(hanssen, f"/api/drafts/item?id={draft_id}")
                self.assertEqual(status, 200)
                self.assertEqual(detail["comments"], updated["comments"])
                self.assertEqual(detail["draft_content"], "🚀更新回复")
                self.assertIn("Alpha", detail["proposal"]["posts"][0]["text"])

                status, zz_login = call(zz, "/api/login", {"access_code": codes["zz_tovarishch"]})
                self.assertEqual(status, 200)
                zz_csrf = zz_login["csrf_token"]
                self.assertEqual(call(zz, "/api/drafts/comment/update", update, zz_csrf)[0], 403)
                reviewed_payload = {"id": draft_id, "revision": edited["revision"]}
                self.assertEqual(call(hanssen, "/api/drafts/reviewed", reviewed_payload)[0], 403)
                self.assertEqual(call(hanssen, "/api/drafts/reviewed", reviewed_payload, hanssen_csrf)[0], 200)
                self.assertEqual(call(hanssen, "/api/drafts?status=pending")[1]["drafts"], [])
                other_pending = call(zz, "/api/drafts?status=pending")[1]["drafts"]
                self.assertEqual(len(other_pending), 1)
                self.assertEqual(other_pending[0]["other_reviews"][0]["username"], "hanssen")
                delete_payload = {"id": draft_id, "comment_id": comment_id, "revision": edited["revision"]}
                self.assertEqual(call(zz, "/api/drafts/comment/delete", delete_payload, zz_csrf)[0], 403)
                status, endorsed = call(zz, "/api/drafts/endorse",
                    {**reviewed_payload, "target_username": "hanssen"}, zz_csrf)
                self.assertEqual(status, 200)
                self.assertEqual(endorsed["my_review"]["decision"], "endorsed")
                self.assertEqual(endorsed["my_review"]["target_username"], "hanssen")
                self.assertEqual(call(zz, "/api/drafts?status=pending")[1]["drafts"], [])
                delete_payload = {"id": draft_id, "comment_id": comment_id, "revision": edited["revision"]}
                self.assertEqual(call(hanssen, "/api/drafts/comment/delete",
                                      delete_payload, hanssen_csrf)[0], 409)
                self.assertEqual(call(hanssen, "/api/drafts/reopen", {"id": draft_id}, hanssen_csrf)[0], 409)
                completed_page = call(hanssen, f"/api/drafts/item?id={draft_id}&proposal=0")[1]
                reopen = {"id": draft_id, "round_token": completed_page["round_token"]}
                status, reopened = call(hanssen, "/api/drafts/reopen", reopen, hanssen_csrf)
                self.assertEqual(status, 200)
                self.assertEqual(len(call(zz, "/api/drafts?status=reviewed")[1]["drafts"]), 1)
                delete_payload["round_token"] = reopened["round_token"]
                status, deleted = call(hanssen, "/api/drafts/comment/delete", delete_payload, hanssen_csrf)
                self.assertEqual(status, 200)
                self.assertEqual(deleted["comments"][0]["deleted_by"], "hanssen")
                self.assertEqual(len(call(hanssen, "/api/drafts?status=pending")[1]["drafts"]), 1)
                status, approved = call(hanssen, "/api/drafts/approve",
                    dict(reviewed_payload, approved=True, round_token=deleted["round_token"]), hanssen_csrf)
                self.assertEqual(status, 200)
                self.assertIsNone(approved["my_review"])
                self.assertTrue(approved["my_approval"])
                self.assertEqual(len(call(hanssen, "/api/drafts?status=pending")[1]["drafts"]), 1)
                status, completed = call(hanssen, "/api/drafts/reviewed", reviewed_payload, hanssen_csrf)
                self.assertEqual(status, 200)
                self.assertEqual(completed["my_review"]["decision"], "reviewed")
                self.assertTrue(completed["my_approval"])
                self.assertEqual(len(call(zz, "/api/drafts?status=reviewed")[1]["drafts"]), 1)
                self.assertEqual(call(hanssen, "/api/drafts/reopen", reopen, hanssen_csrf)[0], 409)
                self.assertEqual(call(hanssen, "/api/drafts/reopen",
                                      dict(reopen, round_token=completed["round_token"]), hanssen_csrf)[0], 200)
                self.assertEqual(call(zz, "/api/drafts?status=pending")[1]["drafts"], [])
                self.assertEqual(call(
                    hanssen, f"/api/drafts/{draft_id}", csrf=hanssen_csrf, method="DELETE")[0], 403)
                self.assertEqual(len(call(hanssen, "/api/drafts?status=pending")[1]["drafts"]), 1)
                self.assertEqual(len(call(zz, "/api/drafts?status=reviewed")[1]["drafts"]), 1)

                path = "/api/drafts/publication"
                url = "https://talk.nervos.org/t/123/2"
                post = {"id": 101, "post_number": 2, "url": url, "created_at": server.utcnow()}
                revision = store.review_document(draft_id)["revision"]
                payload = {"id": draft_id, "revision": revision, "url": url, "previous_post_id": None}
                with patch.object(server.review_publication, "resolve_reply", return_value=post) as resolve:
                    self.assertEqual(call(hanssen, path, payload, hanssen_csrf)[0], 403)
                    self.assertEqual(call(hanssen, "/api/login",
                                          {"access_code": codes["xingtianchunyan"]})[0], 200)
                    operator_home = call(hanssen, "/api/workbench")[1]
                    operator_csrf = operator_home["session"]["csrf_token"]
                    self.assertEqual(call(hanssen, "/api/forum/post", {}, operator_csrf)[0], 404)
                    self.assertEqual(call(hanssen, path, payload, operator_csrf)[0], 409)
                    self.assertEqual(call(hanssen, "/api/drafts/reviewed", payload, operator_csrf)[0], 200)
                    old_client = {key: payload[key] for key in ("id", "revision", "url")}
                    self.assertEqual(call(hanssen, path, old_client, operator_csrf)[0], 409)
                    status, linked = call(hanssen, path, payload, operator_csrf)
                    self.assertEqual(status, 200)
                    resolve.assert_called_once_with(url, "123")
                    published = call(zz, "/api/drafts?status=published")[1]["drafts"]
                    self.assertEqual((published[0]["published_floor"], published[0]["published_url"]), (2, url))
                    self.assertEqual(call(zz, "/api/drafts?status=reviewed")[1]["drafts"], [])
                    delete_path = f"/api/drafts/{draft_id}"
                    code, error = call(hanssen, delete_path, csrf=operator_csrf,
                                       method="DELETE", version=linked["round_token"])
                    self.assertEqual(code, 409)
                    self.assertIn("发布关联", error["error"])
                    self.assertEqual(call(hanssen, path + "/revoke", payload, operator_csrf)[0], 409)
                    revoke = dict(payload, revision=linked["revision"], previous_post_id=101)
                    status, unlinked = call(hanssen, path + "/revoke", revoke, operator_csrf)
                    self.assertEqual(status, 200)
                    self.assertEqual(call(zz, "/api/drafts?status=published")[1]["drafts"], [])
                    for old in (None, revision, linked["round_token"]):
                        self.assertEqual(call(hanssen, f"/api/drafts/{draft_id}", csrf=operator_csrf,
                                              method="DELETE", version=old)[0], 409)
                    current = unlinked["round_token"]
                    self.assertEqual(call(hanssen, delete_path, method="DELETE", version=current)[0], 403)
                    self.assertEqual(call(hanssen, delete_path + "/extra", csrf=operator_csrf,
                                          method="DELETE", version=current)[0], 404)
                    self.assertFalse(store.query("SELECT * FROM audit_events WHERE action='review_draft_archived'"))
                    status, deleted_draft = call(
                        hanssen, f"/api/drafts/{draft_id}", csrf=operator_csrf, method="DELETE",
                        version=unlinked["round_token"])
                    self.assertEqual((status, deleted_draft), (200, {"ok": True}))
                    self.assertEqual(call(hanssen, "/api/drafts?status=pending")[1]["drafts"], [])
                    self.assertEqual(call(zz, "/api/drafts?status=reviewed")[1]["drafts"], [])
                    self.assertIsNone(store.review_draft(draft_id))
                    self.assertEqual(store.query("SELECT * FROM review_draft_reviews"), [])
                    self.assertEqual(store.query("SELECT * FROM review_draft_comments"), [])
                    event = store.audit_events(1)[0]
                    self.assertEqual(
                        (event["actor"], event["action"], event["target"]),
                        (operator_home["session"]["username"], "review_draft_archived", str(draft_id)))
                    self.assertEqual(call(zz, "/api/drafts/archive")[0], 403)
                    item, = call(hanssen, "/api/drafts/archive")[1]["items"]
                    self.assertNotIn("snapshot_json", item)
                    restore = dict(id=draft_id, archive_id=item["archive_id"])
                    self.assertEqual(call(zz, "/api/drafts/restore", restore, zz_csrf)[0], 403)
                    self.assertEqual(call(hanssen, "/api/drafts/restore", restore)[0], 403)
                    self.assertEqual(call(hanssen, "/api/drafts/restore", restore, operator_csrf)[0], 200)
                    self.assertEqual(call(hanssen, "/api/drafts/restore", restore, operator_csrf)[0], 409)
                    self.assertEqual(call(hanssen, "/api/drafts/archive")[1]["items"], [])
                    self.assertEqual(store.review_document(draft_id)["draft_content"], "🚀更新回复")
                    self.assertEqual(store.audit_events(1)[0]["action"], "review_draft_restored")
            finally:
                web_server.shutdown()
                web_server.server_close()
                thread.join(timeout=3)
                for p in reversed(patches):
                    p.stop()


if __name__ == "__main__":
    unittest.main()
