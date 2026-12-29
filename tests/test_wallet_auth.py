from __future__ import annotations

import datetime as dt
import http.client
import json
import tempfile
import threading
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from spark_web import access_codes, server, wallet_auth
from spark_web.storage import Store

ORIGIN = "https://spark-pilot.example"
ADDRESS = "ckt1" + "q" * 45
OTHER = "ckt1" + "p" * 45
MAINNET = "ckb1" + "q" * 45
CHALLENGE = "/api/login/wallet/challenge"
LOGIN = "/api/login/wallet"


class WalletAuthTests(unittest.TestCase):
    def test_allowlist_accepts_both_networks_and_rejects_duplicates_and_invalid_entries(self):
        with patch.object(wallet_auth, "VERIFIER", Path(__file__)), \
             patch.object(wallet_auth, "BROWSER_BUNDLE", Path(__file__)):
            for mapping in ({"hanssen": ADDRESS, "zz_tovarishch": ADDRESS},
                            {"outsider": ADDRESS}, {"hanssen": "abc" + ADDRESS[3:]}):
                with self.subTest(mapping=mapping), patch.object(
                        wallet_auth, "setting", return_value=json.dumps(mapping)):
                    self.assertEqual(wallet_auth.bindings(server.legacy.COMMITTEE_MEMBERS), {})
            with patch.object(wallet_auth, "setting", return_value=json.dumps({"hanssen": ADDRESS})):
                self.assertEqual(wallet_auth.bindings(server.legacy.COMMITTEE_MEMBERS),
                                 {ADDRESS: "hanssen"})
            with patch.object(wallet_auth, "setting", return_value=json.dumps({"hanssen": [ADDRESS, MAINNET]})):
                self.assertEqual(wallet_auth.bindings(server.legacy.COMMITTEE_MEMBERS),
                                 {ADDRESS: "hanssen", MAINNET: "hanssen"})

    def test_challenge_binds_origin_address_expiry_and_cannot_be_reused(self):
        with patch.object(wallet_auth, "_PENDING", {}):
            token, challenge = wallet_auth.issue(ORIGIN, ADDRESS)
            self.assertIn(ORIGIN, challenge.message)
            self.assertIn(ADDRESS, challenge.message)
            self.assertIn("CKB testnet", challenge.message)
            self.assertNotIn(token, challenge.message)
            self.assertIsNone(wallet_auth.consume(token, "https://other.example"))
            self.assertIsNone(wallet_auth.consume(token, ORIGIN))
            token, challenge = wallet_auth.issue(ORIGIN, ADDRESS)
            self.assertEqual(wallet_auth.consume(token, ORIGIN), challenge)
            self.assertIsNone(wallet_auth.consume(token, ORIGIN))
            token, challenge = wallet_auth.issue(ORIGIN, ADDRESS)
            wallet_auth._PENDING[token] = replace(challenge, expires=challenge.expires - dt.timedelta(minutes=10))
            self.assertIsNone(wallet_auth.consume(token, ORIGIN))


class WalletLoginEndpointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / "wallet.db")
        self.root = Path(temp.name)
        with store.transaction() as conn:
            conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                         ("committee-editor", "fixture", "operator", "hanssen", 1, server.utcnow()))
        self.bindings = {ADDRESS: "hanssen", MAINNET: "hanssen"}
        for p in (
            patch.object(server, "STORE", store),
            patch.object(server, "TEAM_MODE", True),
            patch.object(server, "WALLET_BINDINGS", self.bindings),
            patch.object(server, "WALLET_ONLY_LOGIN", False),
            patch.object(server, "_LOGIN_ATTEMPTS", {}),
            patch.object(wallet_auth, "_PENDING", {}),
            patch.dict("os.environ", {"SPARK_TEAM_HTTPS_ORIGIN": ORIGIN}),
        ):
            p.start()
            self.addCleanup(p.stop)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = httpd.server_address[1]
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

    def api(self, path, data=None, *, cookie="", origin=ORIGIN, csrf="", method=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": "spark-pilot.example", "X-Forwarded-Proto": "https",
                   "Origin": origin, "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie.split(";", 1)[0]
        if csrf:
            headers["X-CSRF-Token"] = csrf
        try:
            conn.request(method or ("POST" if data is not None else "GET"), path,
                         json.dumps(data) if data is not None else None, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read()), response.getheader("Set-Cookie", "")
        finally:
            conn.close()

    def test_wallet_page_allows_only_the_default_khie_relay_for_websockets(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/", headers={"Host": "spark-pilot.example", "X-Forwarded-Proto": "https"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        policy = response.getheader("Content-Security-Policy")
        sources = policy.split("connect-src ")[1].split(";")[0].split()
        self.assertEqual([src for src in sources if src.startswith("ws")], ["wss://relay.ckbccc.com"])
        self.assertNotIn("*", sources)
        picker = Path(__file__).resolve().parents[1] / "deploy/railway/wallet-auth/browser.js"
        self.assertIn("connector.hideKhie = false", picker.read_text(encoding="utf-8"))

    def test_same_origin_wallet_login_reuses_existing_role_and_revoking_binding_closes_session(self):
        self.assertEqual(self.api(CHALLENGE, {"address": ADDRESS}, origin="https://other.example")[0], 403)
        self.assertEqual(self.api("/api/workbench")[1]["wallet_login"], ["mainnet", "testnet"])
        status, challenge, pending = self.api(CHALLENGE, {"address": ADDRESS})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly; Secure; SameSite=Strict", pending)
        self.assertIn(ADDRESS, challenge["message"])
        self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie="")[0], 403)
        with patch.object(wallet_auth, "verify", return_value=True) as verify:
            status, login, session = self.api(LOGIN, {"signature": {}}, cookie=pending)
            self.assertEqual(status, 200)
            self.assertTrue(login["csrf_token"])
            self.assertIn("HttpOnly; SameSite=Strict", session)
            self.assertIn("Secure", session)
            self.assertEqual(verify.call_args.args[0].message, challenge["message"])
            self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie=pending)[0], 403)
            self.assertEqual(verify.call_count, 1)
        status, workbench, _ = self.api("/api/workbench", cookie=session)
        self.assertEqual(status, 200)
        self.assertEqual(workbench["session"]["role"], "operator")
        self.assertEqual(workbench["session"]["forum_username"], "hanssen")
        self.bindings.clear()
        self.assertEqual(self.api("/api/workbench", cookie=session)[0], 401)

    def test_web_alias_is_off_by_default_and_only_for_wallet_only_team_mode(self):
        alias = "https://workbench.nervospark.org"
        with patch.dict("os.environ", {"SPARK_WEB_ALIAS_ORIGIN": alias}):
            self.assertEqual(self.api(CHALLENGE, {"address": ADDRESS}, origin=alias)[0], 403)
        with patch.object(server, "WALLET_ONLY_LOGIN", True):
            for invalid in ("", "*", "http://invalid.example", "https://*.example",
                            alias + "/", alias + ":8443", alias + "@invalid.example", "null"):
                with self.subTest(invalid=invalid), patch.dict("os.environ", {"SPARK_WEB_ALIAS_ORIGIN": invalid}):
                    self.assertFalse(server._web_origin_allowed(invalid))
                    self.assertFalse(server._web_origin_allowed(alias))
                    self.assertTrue(server._web_origin_allowed(ORIGIN))

    def test_dual_web_wallet_keeps_exact_signature_origin_and_original_mcp(self):
        alias = "https://workbench.nervospark.org"
        flags = {"SPARK_WEB_ALIAS_ORIGIN": alias, "SPARK_TEAM_MODE": "1", "SPARK_MCP_ENABLED": "1"}
        with patch.object(server, "WALLET_ONLY_LOGIN", True), patch.dict("os.environ", flags), \
             patch.object(wallet_auth, "verify", return_value=True) as verify:
            for outside in (alias + ".example", "http://workbench.nervospark.org", "null", ""):
                self.assertEqual(self.api(CHALLENGE, {"address": ADDRESS}, origin=outside)[0], 403)
            for first, other in ((alias, ORIGIN), (ORIGIN, alias)):
                status, data, cookie = self.api(CHALLENGE, {"address": ADDRESS}, origin=first)
                self.assertEqual(status, 200)
                self.assertIn("Website: " + first + "\n", data["message"])
                self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie=cookie, origin=other)[0], 403)
            verify.assert_not_called()
            for origin in (ORIGIN, alias):
                _, _, ticket = self.api(CHALLENGE, {"address": ADDRESS}, origin=origin)
                status, data, session = self.api(LOGIN, {"signature": {}}, cookie=ticket, origin=origin)
                self.assertEqual(status, 200)
                self.assertNotIn("domain=", session.lower())
                self.assertEqual(verify.call_args.args[0].origin, origin)
                self.assertEqual(self.api("/api/workbench", cookie=session)[1]["mcp_endpoint"], ORIGIN + "/mcp")
                opts = dict(cookie=session, origin=origin)
                self.assertEqual(self.api("/api/ai/manage", {"action": "list"}, **opts)[0], 403)
                opts["csrf"] = data["csrf_token"]
                self.assertEqual(self.api("/api/ai/manage", {"action": "list"}, **opts)[0], 200)
                self.assertEqual(self.api("/api/logout", {}, **opts)[0], 200)
                self.assertEqual(self.api("/api/workbench", cookie=session)[0], 401)

    def test_committee_grant_needs_bound_session_origin_csrf_and_enabled_server(self):
        _, _, pending = self.api(CHALLENGE, {"address": ADDRESS})
        with patch.object(wallet_auth, "verify", return_value=True):
            _, login, session = self.api(LOGIN, {"signature": {}}, cookie=pending)
        request = {"action": "create", "prepare": True}
        path = "/api/ai/manage"
        csrf = login["csrf_token"]
        with patch.dict("os.environ", {"SPARK_MCP_ENABLED":"0"}):
            self.assertEqual(self.api(path, request, cookie=session, csrf=csrf)[0], 403)
        with patch.dict("os.environ", {"SPARK_TEAM_MODE":"1", "SPARK_MCP_ENABLED":"1"}):
            self.assertTrue(self.api("/api/workbench", cookie=session)[1]["mcp_enabled"])
            self.assertEqual(self.api(path, request, cookie=session)[0], 403)
            self.assertEqual(self.api(path, request, cookie=session, csrf=csrf, origin="https://other.example")[0], 403)
            status, secret, _ = self.api(path, request, cookie=session, csrf=csrf)
            self.assertEqual(status, 200)
            self.assertIn("token", secret)
            _, result, _ = self.api(path, {"action":"list"}, cookie=session, csrf=csrf)
            self.assertNotIn(secret["token"], str(result))
            self.assertEqual(len(result["grants"]), 1)
            self.bindings.clear()
            self.assertNotEqual(self.api(path, request, cookie=session, csrf=csrf)[0], 200)

    def test_both_bound_addresses_open_the_same_workbench_account(self):
        with patch.object(server, "WALLET_ONLY_LOGIN", True), patch.object(wallet_auth, "verify", return_value=True) as verify:
            for address, network in ((ADDRESS, "testnet"), (MAINNET, "mainnet")):
                with self.subTest(network=network):
                    status, challenge, pending = self.api(CHALLENGE, {"address": address})
                    self.assertEqual(status, 200)
                    self.assertIn(f"CKB {network}", challenge["message"])
                    status, _, cookie = self.api(LOGIN, {"signature": {}}, cookie=pending)
                    self.assertEqual(status, 200)
                    self.assertEqual(verify.call_args.args[0].network, network)
                    status, data, _ = self.api("/api/workbench", cookie=cookie)
                    self.assertEqual(status, 200)
                    self.assertEqual(data["session"]["username"], "committee-editor")
                    self.assertEqual(data["session"]["role"], "operator")
                    self.assertEqual(self.api("/api/drafts", cookie=cookie)[0], 200)

    def test_wallet_only_provisions_operator_after_successful_signature(self):
        self.bindings[OTHER] = "zz_tovarishch"
        with patch.object(server, "WALLET_ONLY_LOGIN", True):
            _, _, pending = self.api(CHALLENGE, {"address": OTHER})
            with patch.object(wallet_auth, "verify", return_value=False):
                self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie=pending)[0], 403)
            self.assertEqual(server.STORE.query(
                "SELECT username FROM users WHERE forum_username=?", ("zz_tovarishch",)), [])

            _, _, pending = self.api(CHALLENGE, {"address": OTHER})
            with patch.object(wallet_auth, "verify", return_value=True):
                status, _, cookie = self.api(LOGIN, {"signature": {}}, cookie=pending)
            self.assertEqual(status, 200)
            self.assertEqual(self.api("/api/workbench", cookie=cookie)[1]["session"]["role"], "operator")

    def test_wallet_only_keeps_explicit_viewer_role(self):
        with server.STORE.transaction() as conn:
            conn.execute("UPDATE users SET role='viewer' WHERE forum_username='hanssen'")
        with patch.object(server, "WALLET_ONLY_LOGIN", True), patch.object(wallet_auth, "verify", return_value=True):
            _, _, pending = self.api(CHALLENGE, {"address": MAINNET})
            status, _, cookie = self.api(LOGIN, {"signature": {}}, cookie=pending)
        self.assertEqual(status, 200)
        self.assertEqual(self.api("/api/workbench", cookie=cookie)[1]["session"]["role"], "viewer")

    def test_unbound_and_invalid_signatures_cannot_create_a_session(self):
        _, _, pending = self.api(CHALLENGE, {"address": OTHER})
        with patch.object(wallet_auth, "verify") as verify:
            self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie=pending)[0], 403)
            verify.assert_not_called()
        _, _, pending = self.api(CHALLENGE, {"address": ADDRESS})
        with patch.object(wallet_auth, "verify", return_value=False):
            self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie=pending)[0], 403)
        self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie=pending)[0], 403)
        self.assertEqual(server.STORE.query("SELECT token_hash FROM sessions"), [])

    def test_guest_projection_forbids_internal_apis_and_logout_revokes_session(self):
        self.bindings.clear()
        post = {"id": 12345, "title": "Public title", "url": "https://other.invalid",
                "ai_classify_reason": "Internal reasoning", "excerpt": "Cached draft"}
        board = {"classified": {"in_progress": [post]}, "errors": ["internal error"]}
        with patch.object(server, "WALLET_ONLY_LOGIN", True), \
             patch.object(wallet_auth, "available", return_value=True), \
             patch.object(server.legacy, "load_cache", return_value=board):
            self.assertEqual(self.api("/api/workbench")[1]["wallet_login"], ["mainnet", "testnet"])
            self.assertTrue(self.api("/api/workbench")[1]["wallet_only"])
            _, _, pending = self.api(CHALLENGE, {"address": OTHER})
            with patch.object(wallet_auth, "verify", return_value=False):
                self.assertEqual(self.api(LOGIN, {"signature": {}}, cookie=pending)[0], 403)
            _, _, pending = self.api(CHALLENGE, {"address": OTHER})
            with patch.object(wallet_auth, "verify", return_value=True):
                status, login, session = self.api(LOGIN, {"signature": {}}, cookie=pending)
            self.assertEqual(status, 200)
            status, workbench, _ = self.api("/api/workbench", cookie=session)
            self.assertEqual(status, 200)
            self.assertEqual(workbench["session"]["role"], "guest")
            self.assertIs(workbench["config"]["notion_enabled"], False)
            self.assertEqual(set(workbench), {"board", "timeline", "config", "session"})
            expected = {"id": 12345, "title": "Public title", "url": "https://talk.nervos.org/t/12345"}
            self.assertEqual(workbench["board"]["classified"]["in_progress"], [expected])
            self.assertEqual(workbench["timeline"], [expected])
            for path in ("/api/state", "/api/drafts", "/api/meeting-items", "/api/notion/overview",
                         "/api/settings/forum", "/api/knowledge", "/api/audit"):
                with self.subTest(path=path):
                    self.assertEqual(self.api(path, cookie=session)[0], 401)
            csrf = login["csrf_token"]
            self.assertEqual(self.api("/api/notion/test", {}, cookie=session, csrf=csrf)[0], 403)
            self.assertEqual(self.api("/api/refresh", {}, cookie=session, csrf=csrf)[0], 403)
            self.assertEqual(self.api("/api/tasks/1", cookie=session, csrf=csrf, method="DELETE")[0], 403)
            self.assertEqual(self.api("/api/logout", {}, cookie=session)[0], 403)
            status, _, expired = self.api("/api/logout", {}, cookie=session, csrf=csrf)
            self.assertEqual(status, 200)
            self.assertIn("Max-Age=0; Secure", expired)
            self.assertEqual(self.api("/api/workbench", cookie=session)[0], 401)

    def test_wallet_only_mode_rejects_access_codes_and_legacy_admin_sessions(self):
        with server.STORE.transaction() as conn:
            conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                         ("committee-admin", "fixture", "administrator", "xingtianchunyan", 1, server.utcnow()))
        with patch.object(server, "SESSION_SECRET", "fixture"):
            issued = access_codes.issue_batch(ORIGIN, store=server.STORE, secret="fixture", root=self.root)
            admin_code = {"access_code": issued["codes"]["xingtianchunyan"]}
            member_code = {"access_code": issued["codes"]["hanssen"]}
            status, _, session = self.api("/api/login", admin_code)
            self.assertEqual(status, 200)
            self.assertEqual(self.api("/api/workbench", cookie=session)[1]["session"]["role"], "administrator")

            with patch.object(server, "WALLET_ONLY_LOGIN", True):
                self.assertEqual(self.api("/api/login", member_code)[0], 404)
                self.assertEqual(self.api("/api/login/recovery", member_code)[0], 403)
                self.assertEqual(self.api("/admin/recovery")[0], 404)
                self.assertEqual(self.api("/api/workbench", cookie=session)[0], 401)

            self.assertEqual(self.api("/api/login", member_code)[0], 200)
