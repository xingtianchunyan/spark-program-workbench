import asyncio
import base64
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from spark_web import agenda_rounds, mcp_access as auth, mcp_tools as tools
from spark_web.storage import Store, utcnow


class CommitteeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name)/"work.db")
        self.bindings = {"wallet1": "hanssen", "wallet2": "xingtianchunyan", "wallet3": "zz_tovarishch"}
        self.week = tools.current()
        with self.store.transaction() as conn:
            for member in self.bindings.values():
                conn.execute("INSERT INTO users VALUES(?,'','operator',?,1,?)", ("user-"+member, member, utcnow()))
            agenda_rounds.sync(conn, self.week, {"101": dict(title="测试", bucket="pre_review")}, [], utcnow())
        self.tools = {}
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        tools.register_tools(register)
        for method, value in (("load_data", {}), ("load_cache", {})):
            p = patch.object(tools.legacy, method, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.access = self.web("create", prepare=True)["token"]

    def web(self, action, wallet="wallet1", **args):
        member = self.bindings[wallet]
        session = dict(auth_method="wallet", username="user-"+member, forum_username=member)
        return auth.manage(self.store, session, wallet, self.bindings, dict(action=action, **args))

    def call(self, name, token=None, **args):
        with self.store.transaction() as conn:
            grant = auth.lookup(conn, token or self.access, "access", self.bindings)[0]
            return tools.clean(self.tools[name](conn, grant, **args))

    def vote(self, token=None, topic="101"):
        version = self.call("get_project", topic_id=topic)["version"]
        return self.call("prepare_vote", token, topic_id=topic, version=version, decision="拒绝", note="具体原因")["proposal_id"]

    def test_leaning_needs_confirmation_and_counts_once(self):
        profile = self.call("my_profile")
        self.assertEqual(profile["counted_as"]["拒绝 · 偏 Pending"], "待定")
        self.assertNotIn("拒绝 · 可重提", profile["choices"])
        version = self.call("get_project", topic_id="101")["version"]
        with self.assertRaises(ValueError):
            self.call("prepare_vote", topic_id="101", version=version, decision="拒绝 · 可重提", note="旧")
        key = self.call("prepare_vote", topic_id="101", version=version,
                        decision="待定 · 偏拒绝", note="具体原因")["proposal_id"]
        self.assertEqual(self.store.meeting_opinions("101", self.week), [])
        self.web("confirm", id=key)
        obj = self.call("get_project", topic_id="101")
        self.assertEqual(obj["votes"], {"拒绝": 1})
        self.assertEqual(obj["opinions"][0]["decision"], "待定 · 偏拒绝")
        self.assertEqual(obj["opinions"][0]["counted_as"], "拒绝")
        self.assertFalse(obj["majority"])

    def test_private_vote_owner_and_replay(self):
        self.assertEqual(self.call("my_pending")["projects"]["total"], 1)
        key = self.vote()
        self.assertEqual(key, self.vote())
        self.assertEqual(self.web("list", "wallet3")["pending"], [])
        with self.assertRaises(PermissionError):
            self.web("confirm", "wallet3", id=key)
        self.assertEqual(self.store.meeting_opinions("101", self.week), [])
        self.web("confirm", id=key)
        self.assertEqual(self.store.meeting_opinions("101", self.week)[0]["username"], "hanssen")
        self.assertEqual(self.call("my_pending")["projects"]["total"], 0)
        with self.assertRaises(ValueError):
            self.web("confirm", id=key)
        key = self.vote(self.web("create", "wallet3", prepare=True)["token"])
        self.web("confirm", "wallet3", id=key)
        self.assertEqual(self.call("meeting_decisions")["items"][0]["outcome"], "拒绝")

    def test_access(self):
        for token in (self.web("create")["token"], self.web("create", "wallet2", prepare=True)["token"]):
            with self.assertRaises(PermissionError):
                self.vote(token)
        with self.assertRaises(PermissionError):
            auth.manage(self.store, {"username": "guest"}, "", self.bindings, {"action": "create"})
        key = self.vote()
        gid = self.web("list")["grants"][0]["id"]
        self.web("revoke", id=gid)
        with self.assertRaises(ValueError):
            self.web("confirm", id=key)
        with self.assertRaises(PermissionError):
            self.call("my_profile")
        new = self.web("create")["token"]
        self.bindings.clear()
        with self.assertRaises(PermissionError):
            self.call("my_profile", new)

    def test_phase_and_stale(self):
        for i, bucket in enumerate(("pending", "in_progress", "submitted"), 1):
            topic = str(i)
            with self.store.transaction() as conn:
                agenda_rounds.sync(conn, self.week, {topic: dict(bucket=bucket, title=bucket, latest_op_floor=2)}, [], utcnow())
                tools.save_agenda(conn, dict(updated_at="now", items={bucket:[dict(post_id=i)]}), {})
            if bucket == "submitted":
                with self.assertRaises(ValueError):
                    self.vote(topic=topic)
                continue
            key = self.vote(topic=topic)
            with self.store.transaction() as conn:
                agenda_rounds.sync(conn, self.week, {topic: dict(bucket=bucket, title=bucket, latest_op_floor=3)}, [], utcnow())
            with self.assertRaises(ValueError):
                self.web("confirm", id=key)

    def test_draft_approval(self):
        draft_id = self.store.save_review_draft("101", "A", "", "reply", "A 🌱 text", reply_week=self.week)
        self.assertEqual(self.call("list_drafts")["items"][0]["id"], draft_id)
        def proposal(name="prepare_review", **args):
            version = self.call("get_draft", draft_id=draft_id)["version"]
            return self.call(name, draft_id=draft_id, version=version, **args)["proposal_id"]
        stale = proposal(decision="approved")
        key = proposal("prepare_comment", quote="🌱 text", note="请修改")
        self.assertFalse(self.store.review_document(draft_id)["comments"])
        self.web("confirm", id=key)
        doc = self.call("get_draft", draft_id=draft_id)
        self.assertEqual(doc["comments"][0]["quote"], "🌱 text")
        with self.assertRaises(ValueError):
            self.web("confirm", id=stale)
        stale = proposal(decision="approved")
        self.store.save_meeting_opinion("101", self.week, "zz_tovarishch", "待定", "更新")
        with self.assertRaises(ValueError):
            self.web("confirm", id=stale)
        self.web("confirm", id=proposal(decision="approved"))
        approved = self.call("get_draft", draft_id=draft_id)
        self.assertTrue(approved["my_approval"])
        self.assertIsNone(approved["my_review"])
        self.assertEqual(approved["viewer_status"], "pending")
        self.web("confirm", id=proposal(decision="reviewed"))
        self.assertEqual(self.call("get_draft",draft_id=draft_id)["my_review"]["decision"],"reviewed")
        with self.assertRaises(ValueError):
            proposal(decision="reviewed")

    def test_reclassified_or_edited_content_cannot_be_confirmed(self):
        key = self.vote()
        with patch.object(tools.legacy, "load_cache", return_value={"classified":{"completion":[{"id":101}]}}):
            with self.assertRaises(ValueError):
                self.web("confirm", id=key)
        d = self.store.save_review_draft("101", "A", "", "reply", "Old", reply_week=self.week)
        doc = self.call("get_draft", draft_id=d)
        p = self.call("prepare_review", draft_id=d, version=doc["version"], decision="approved")
        self.store.edit_review_draft(d, doc["revision"], "New", actor="editor")
        with self.assertRaises(ValueError):
            self.web("confirm", id=p["proposal_id"])
        self.assertFalse(self.store.review_document(d)["other_reviews"])

    def test_sensitive_data(self):
        self.assertEqual(tools.clean("ckb1"+"z"*40+" sk-"+"x"*24+" 0x"+"c"*64), "[已隐藏] [已隐藏] [已隐藏]")
        self.assertNotIn(self.access, str(self.store.query("SELECT * FROM ai_tokens")))
        self.assertNotIn(self.access, str(self.store.audit_events()))

    @patch.dict(os.environ, SPARK_TEAM_HTTPS_ORIGIN="https://test.example")
    def test_consent_can_narrow_but_never_expand_client_scopes(self):
        for requested, choice, allowed in [
            (True, {}, False), (True, {"prepare": False}, False), (True, {"prepare": "true"}, False),
            (False, {"prepare": True}, False), (True, {"prepare": True}, True),
        ]:
            request = dict(client_id="fixture", name="Client", redirect_uri="https://claude.ai/api/mcp/auth_callback",
                           scopes=[auth.READ, auth.PREPARE] if requested else [auth.READ])
            with self.store.transaction() as conn:
                conn.execute("INSERT INTO ai_requests VALUES(?,?,?)", ("example", json.dumps(request), auth.now()+60))
            self.assertEqual(self.web("inspect", id="example")["prepare"], requested)
            callback = self.web("consent", id="example", **choice)["redirect"]
            code = parse_qs(urlsplit(callback).query)["code"][0]
            with self.store.read_snapshot() as conn:
                grant, _, extra = auth.lookup(conn, code, "code", self.bindings)
                self.assertEqual(bool(grant["prepare"]), allowed)
                self.assertEqual(extra["scopes"], [auth.READ, auth.PREPARE] if allowed else [auth.READ])
            with self.assertRaisesRegex(ValueError, "过期"):
                self.web("consent", id="example", prepare=True)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Railway SDK only")
    def test_transport(self):
        asyncio.run(self.transport())

    async def transport(self):
        import httpx
        from spark_web.mcp_service import make_app
        origin = "https://test.example"
        app = make_app(self.store, origin, self.bindings)
        rx, tx = asyncio.Queue(), asyncio.Queue()
        task = asyncio.create_task(app({"type":"lifespan","asgi":{"version":"3.0"}}, rx.get, tx.put))
        await rx.put({"type":"lifespan.startup"})
        self.assertEqual((await tx.get())["type"], "lifespan.startup.complete")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
                headers = {"Accept":"application/json, text/event-stream"}
                async def rpc(method, **params):
                    return await client.post("/mcp", headers=headers,
                        json={"jsonrpc":"2.0", "id":1, "method":method, "params":params})
                anonymous = await rpc("tools/list")
                self.assertEqual(anonymous.status_code, 401)
                self.assertIn(origin+"/.well-known/oauth-protected-resource/mcp",
                              anonymous.headers["www-authenticate"])
                headers["Authorization"] = "Bearer "+self.access
                headers["Origin"] = "https://wrong.example"
                self.assertEqual((await rpc("tools/list")).status_code, 403)
                headers.pop("Origin")
                value = (await rpc("tools/list")).json()["result"]["tools"]
                self.assertEqual({r["name"] for r in value}, set(self.tools))
                schemas = {r["name"]: r["inputSchema"] for r in value}
                self.assertEqual(set(schemas["get_review_focus"]["properties"]),
                                 {"topic_id", "week", "floor", "subject", "version"})
                self.assertEqual(schemas["get_review_focus"]["required"], ["topic_id"])
                self.assertEqual(set(schemas["get_project"]["properties"]), {"topic_id"})
                for t in value:
                    self.assertNotIn("grant", t["inputSchema"]["properties"])
                    write = t["name"].startswith("prepare_")
                    scopes = [auth.READ, auth.PREPARE] if write else [auth.READ]
                    self.assertEqual(t["_meta"]["securitySchemes"], [{"type": "oauth2", "scopes": scopes}])
                    self.assertEqual(t["annotations"]["readOnlyHint"], not write)
                    self.assertFalse(t["annotations"]["destructiveHint"])
                    self.assertFalse(t["annotations"]["openWorldHint"])
                r = await rpc("tools/call", name="my_profile", arguments={})
                self.assertIn("hanssen", r.text)
                from spark_web import project_tracking
                with tempfile.TemporaryDirectory() as root, patch.object(
                        project_tracking, "PROJECT_TRACKING_PATH", Path(root)/"test.json"):
                    project_tracking.save({"projects":[dict(topic_id=101, actual_completion="2026-12-17")]})
                    original = headers["Authorization"]
                    denied = await rpc("tools/call", name="list_timeline", arguments={})
                    self.assertNotIn("actual_completion", denied.text)
                    headers["Authorization"] = "Bearer "+self.web("create", wallet="wallet2", prepare=False)["token"]
                    for name, args in (("list_timeline", {"topic_id":"101"}), ("list_projects", {"bucket":"timeline"})):
                        response = await rpc("tools/call", name=name, arguments=args)
                        self.assertIn("2026-12-17", response.text)
                    headers["Authorization"] = original
                project = await rpc("tools/call", name="get_project", arguments={"topic_id":"101"})
                self.assertIn("version", project.text)
                for name, args, marker in [
                        ("search_ecosystem", {"query": "#101"}, "references_only"),
                        ("list_topic_posts", {"topic_id": "101"}, "uncached"),
                        ("read_topic_post", {"topic_id": "101", "floor": 6}, "cached")]:
                    reply = (await rpc("tools/call", name=name, arguments=args)).json()["result"]
                    self.assertFalse(reply.get("isError"))
                    self.assertIn(marker, reply["content"][0]["text"])
                # Exercise the real Streamable HTTP tool schema, not only the Python helpers.
                self.store.save_meeting_opinion("101", self.week, "hanssen", "待定", "补充演示")
                for tool, marker in (("weekly_brief", "委员会决议纪要"), ("list_meeting_weeks", "selectable"),
                                     ("check_weekly_minutes", "actionable"), ("meeting_decisions", "row_id")):
                    reply = (await rpc("tools/call", name=tool, arguments={})).json()["result"]
                    self.assertFalse(reply.get("isError"))
                    self.assertIn(marker, reply["content"][0]["text"])
                resource = (await client.get("/.well-known/oauth-protected-resource/mcp")).json()
                self.assertEqual(resource["resource"], origin+"/mcp")
                self.assertEqual((await client.get("/.well-known/oauth-protected-resource")).json(), resource)
                self.assertEqual(set(resource["scopes_supported"]), {auth.READ, auth.PREPARE})
                discovery = (await client.get("/.well-known/oauth-authorization-server")).json()
                issuer = discovery["issuer"]
                self.assertIn("none", discovery["token_endpoint_auth_methods_supported"])
                self.assertIn("S256", discovery["code_challenge_methods_supported"])
                redirect = "https://chatgpt.com/connector/oauth/test-client"
                opts = dict(redirect_uris=[redirect], token_endpoint_auth_method="none",
                            grant_types=["authorization_code","refresh_token"])
                claude = "https://claude.ai/api/mcp/auth_callback"
                for invalid in ("https://wrong.example/", claude+"/more", claude+"?next=test",
                                "https://claude.ai.example.org/api/mcp/auth_callback"):
                    bad = await client.post("/register", json=dict(opts, redirect_uris=[redirect, invalid]))
                    self.assertEqual(bad.status_code, 400)
                reg = await client.post("/register", json=opts)
                cid = reg.json()["client_id"]
                verifier = "v"*48
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
                args = dict(client_id=cid, redirect_uri=redirect, state="123", resource=origin+"/mcp",
                            code_challenge=challenge, code_challenge_method="S256", response_type="code")
                result = await client.get("/authorize", params=args)
                key = parse_qs(urlsplit(result.headers["Location"]).fragment)["ai_authorize"][0]
                with patch.dict(os.environ, SPARK_TEAM_HTTPS_ORIGIN=origin):
                    self.assertTrue(self.web("inspect", id=key)["prepare"])
                    callback = self.web("consent", id=key, prepare=True)["redirect"]
                params = parse_qs(urlsplit(callback).query)
                self.assertEqual(params["iss"], [issuer])
                data = dict(grant_type="authorization_code", code=params["code"][0], client_id=cid,
                            code_verifier=verifier, redirect_uri=redirect, resource=origin+"/mcp")
                self.assertEqual((await client.post("/token",data=dict(data,code_verifier="a"*48))).status_code,400)
                wrong = await client.post("/token", data=dict(data, resource="https://wrong.example"))
                self.assertEqual(wrong.status_code, 400)
                token = (await client.post("/token",data=data)).json()
                self.assertIn("access_token",token)
                self.assertEqual(token["scope"], auth.READ + " " + auth.PREPARE)
                self.assertEqual((await client.post("/token",data=data)).status_code,400)
                headers["Authorization"] = "Bearer "+token["access_token"]
                self.assertEqual((await rpc("tools/list")).status_code,200)
                refresh = dict(client_id=cid, grant_type="refresh_token", refresh_token=token["refresh_token"],
                               scope=auth.READ)
                new = (await client.post("/token",data=refresh)).json()
                self.assertIn("access_token", new)
                self.assertEqual((await rpc("tools/list")).status_code,401)
                self.assertEqual((await client.post("/token",data=refresh)).status_code,400)
                headers["Authorization"] = "Bearer "+new["access_token"]
                self.assertEqual((await rpc("tools/list")).status_code, 200)
                args = dict(topic_id="101", version="invalid", decision="待定", note="核对授权")
                blocked = await rpc("tools/call", name="prepare_vote", arguments=args)
                self.assertIn("此连接仅限读取", blocked.text)
                response = blocked.json()["result"]
                self.assertTrue(response["isError"])
                challenge = response["_meta"]["mcp/www_authenticate"][0]
                self.assertIn('error="insufficient_scope"', challenge)
                self.assertIn('scope="committee.read committee.prepare"', challenge)
                self.assertIn(origin+"/.well-known/oauth-protected-resource/mcp", challenge)
                self.assertEqual(self.web("list")["pending"], [])
                self.assertEqual(new["scope"], auth.READ)
                self.assertFalse(next(g for g in self.web("list")["grants"] if g["label"] == "ChatGPT")["prepare"])
                # A personal bearer token must respect the same private-suggestion boundary.
                headers["Authorization"] = "Bearer " + self.web("create")["token"]
                self.assertIn("hanssen", (await rpc("tools/call", name="my_profile", arguments={})).text)
                denied = await rpc("tools/call", name="prepare_vote", arguments=args)
                self.assertTrue(denied.json()["result"]["isError"])
                await self.check_clients(client, origin, opts, claude, verifier, headers, rpc)
        finally:
            await rx.put({"type":"lifespan.shutdown"})
            await task

    async def check_clients(self, client, origin, opts, claude, verifier, headers, rpc):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        for redirect, method, name in (
            (claude, "none", "Claude"),
            (claude, "client_secret_post", "Claude"),
            ("https://chatgpt.com/connector_platform_oauth_redirect", "client_secret_basic", "ChatGPT"),
        ):
            registration = await client.post("/register", json=dict(opts, redirect_uris=[redirect],
                                               token_endpoint_auth_method=method))
            self.assertEqual(registration.status_code, 201)
            client_id = registration.json()["client_id"]
            args = dict(client_id=client_id, redirect_uri=redirect, resource=origin+"/mcp", state="example",
                        code_challenge=challenge, code_challenge_method="S256", response_type="code")
            response = await client.get("/authorize", params=args)
            key = parse_qs(urlsplit(response.headers["Location"]).fragment)["ai_authorize"][0]
            with patch.dict(os.environ, SPARK_TEAM_HTTPS_ORIGIN=origin):
                self.assertEqual(self.web("inspect", id=key)["label"], name)
                callback = self.web("consent", id=key)["redirect"]
            self.assertTrue(callback.startswith(redirect+"?"))
            params = parse_qs(urlsplit(callback).query)
            self.assertEqual(params["state"], ["example"])
            form, credentials = {"client_id": client_id}, {}
            if method == "client_secret_post":
                form["client_secret"] = registration.json()["client_secret"]
            if method == "client_secret_basic":
                credentials["auth"] = (client_id, registration.json()["client_secret"])
                form.pop("client_id")  # Basic may supply the client ID in the header alone.
            data = dict(form, grant_type="authorization_code", code=params["code"][0],
                        code_verifier=verifier, redirect_uri=redirect, resource=origin+"/mcp")
            if method == "client_secret_basic":
                denied = await client.post("/token", data=data, auth=(client_id, "wrong"))
                self.assertEqual(denied.status_code, 401)
            token = (await client.post("/token", data=data, **credentials)).json()
            self.assertEqual(token["scope"], auth.READ)
            refresh = dict(form, grant_type="refresh_token", refresh_token=token["refresh_token"])
            wider = await client.post("/token", data=dict(refresh, scope=auth.READ+" "+auth.PREPARE), **credentials)
            self.assertEqual(wider.status_code, 400)
            rotated = (await client.post("/token", data=refresh, **credentials)).json()
            self.assertEqual(rotated["scope"], auth.READ)
            headers["Authorization"] = "Bearer " + rotated["access_token"]
            profile = await rpc("tools/call", name="my_profile", arguments={})
            self.assertIn("hanssen", profile.text)
            revoked = await client.post("/revoke", data=dict(form, token=rotated["refresh_token"]),
                                        **credentials)
            self.assertEqual(revoked.status_code, 200)
            self.assertEqual((await rpc("tools/list")).status_code, 401)
