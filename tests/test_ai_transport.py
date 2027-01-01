"""Public Talk material with local, protocol-level provider doubles only."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import socket
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import test_ai_connections as fixtures
import test_personal_ai as personal
from spark_web import ai_providers as catalog, ai_transport as ai, ai_usage, forum, legacy, server

TOKEN = "fake-secret-text-token"
ROOT = "https://one.example.com/v1"
CHAT = {"choices": [{"message": {"content": "收到"}, "finish_reason": "stop"}]}
RESP = {"status": "completed", "output": [{"type": "message", "content": [
    {"type": "output_text", "text": "收到"}]}]}
MSG = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "收到"}]}


def result(data):
    return BytesIO(json.dumps(data, ensure_ascii=False).encode())


def events(*rows):
    class Fragmented(BytesIO):
        headers = {"Content-Type": "text/event-stream; charset=utf-8"}

        def read1(self, size):
            return super().read1(5)  # split a Chinese character and the line framing
    wire = ": heartbeat\r\n\r\n" + "".join(
        "data: " + (r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\r\n\r\n" for r in rows)
    return Fragmented(wire.encode())


def delta(content="", finish=None):
    return {"choices": [{"delta": dict(content=content, reasoning_content="PRIVATE"), "finish_reason": finish}]}


class TextProtocols(unittest.TestCase):
    def setUp(self):
        self.post = fixtures.seedsong()
        self.logs = self.enterContext(redirect_stdout(StringIO()))

    def request(self, provider, response, *, draft=True):
        base = ROOT if catalog.is_custom(provider) else ""
        key = catalog.bind_key(provider, TOKEN, base)
        with patch.object(ai, "_open", return_value=response) as send, \
                ai_usage.operation("reply_draft" if draft else "translate"):
            content, error = ai.generate(provider, key, self.post, "vendor/model")
        send.assert_called_once()
        req = send.call_args.args[0]
        self.assertEqual(send.call_args.kwargs["custom"], bool(base))
        self.assertNotIn(self.post, self.logs.getvalue())
        self.assertNotIn(TOKEN, self.logs.getvalue() + str(error))
        return content, error, req, json.loads(req.data)

    def test_catalog_uses_only_selected_destination_protocol_and_header(self):
        for item in catalog.catalog():
            with self.subTest(item=item["id"]):
                p = item["protocol"]
                data = {"chat": CHAT, "messages": MSG, "responses": RESP}[p]
                content, error, req, body = self.request(item["id"], result(data), draft=False)
                self.assertEqual((content, error), ("收到", None))
                self.assertEqual(body["model"], "vendor/model")
                self.assertTrue(req.full_url.startswith((ROOT if item["custom"] else catalog.service(item["id"])[2]) + "/"))
                self.assertTrue(req.full_url.endswith(dict(chat="/chat/completions", messages="/messages",
                                                          responses="/responses")[p]))
                self.assertNotIn(TOKEN, req.full_url + str(body))
                self.assertNotIn("stream", body)
                if p == "messages":
                    self.assertEqual(req.get_header("X-api-key"), TOKEN)
                    self.assertIsNone(req.get_header("Authorization"))
                    self.assertIn("max_tokens", body)
                else:
                    self.assertEqual(req.get_header("Authorization"), "Bearer " + TOKEN)
                    self.assertIsNone(req.get_header("X-api-key"))
                if p == "responses":
                    self.assertFalse(body["store"])
                    self.assertEqual(body["input"], self.post)
                else:
                    self.assertEqual(body["messages"][-1]["content"], self.post)

    def test_streaming_drafts_accept_only_completed_text_or_complete_json(self):
        for provider, response in (
                ("siliconflow", events(delta("收"), delta("到"), delta(finish="stop"), "[DONE]")),
                ("kimi", result(CHAT)),
                ("anthropic", events({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "收到"}},
                                     {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
                                     {"type": "message_stop"})),
                ("openai_responses", events({"type": "response.completed", "response": RESP}))):
            with self.subTest(provider=provider):
                content, error, req, body = self.request(provider, response)
                self.assertEqual((content, error), ("收到", None))
                self.assertTrue(body["stream"])

    def test_stream_interruptions_truncation_echo_and_malformed_outputs_fail_closed(self):
        for provider, response in (
                ("kimi", events(delta("半"))), ("siliconflow", events(delta("半"), "[DONE]")),
                ("kimi", events(delta("半", "length"), "[DONE]")),
                ("kimi", events(delta("半"), {"error": {"message": TOKEN}})),
                ("kimi", events(delta("fake-secret-"), delta("text-token", "stop"), "[DONE]")),
                ("kimi", result({"choices": [{"message": {"content": "半"}, "finish_reason": "length"}]})),
                ("anthropic", events({"type": "message_stop"})),
                ("anthropic", result(dict(MSG, stop_reason="max_tokens"))),
                ("openai_responses", events({"type": "response.incomplete", "response": RESP})),
                ("openai_responses", result(dict(RESP, status="incomplete"))),
                ("custom", result({"error": TOKEN})), ("kimi", BytesIO(TOKEN.encode()))):
            content, error, _, _ = self.request(provider, response)
            self.assertIsNone(content)
            self.assertTrue(error)
        self.assertNotIn("spark_ai_usage", self.logs.getvalue())

    def test_limits_and_http_errors_never_replay(self):
        with patch.object(ai, "_MAX_BYTES", 10):
            self.assertIsNone(self.request("kimi", result(CHAT))[0])
        for failure, hint in [(TimeoutError(TOKEN), "超时"), (ConnectionResetError(TOKEN), "中断")] + [
                (HTTPError(ROOT, code, TOKEN, {}, BytesIO(TOKEN.encode())), hint)
                for code, hint in ((302, "跳转"), (401, "认证失败"), (429, "受限"), (404, "模型"), (503, "服务"))]:
            with patch.object(ai, "_open", side_effect=failure) as send:
                answer, error = ai.generate("kimi", TOKEN, self.post)
                send.assert_called_once()
                self.assertIsNone(answer)
                self.assertIn(hint, error)
                self.assertNotIn(TOKEN, error + self.logs.getvalue())
        with patch.object(ai.time, "monotonic", side_effect=[2, 3, 5]):
            with self.assertRaises(TimeoutError):
                list(ai._read(result(CHAT), 4))

    def test_bad_routes_cannot_send_any_key(self):
        for value in ("", "http://ai.example.com", "https://user@ai.example.com", ROOT + "?key=test", ROOT + "#x",
                      ROOT + "/../x", ROOT + "/%2e/x", ROOT + "/chat/completions/chat/completions",
                      ROOT + "/messages", "https://localhost", "https://127.0.0.1",
                      "https://x.example.org:444", "https://[::1]/v1", "https://metadata.google.internal"):
            with self.assertRaises(ValueError, msg=value):
                catalog.validate("custom", "text", value)
        self.assertEqual(catalog.validate("custom", "text", "https://ONE.Example.com:443/v1/chat/completions/"),
                         ("text", ROOT))
        with patch.object(ai, "_open") as send:
            for provider, key in (("custom", TOKEN), ("kimi", catalog.bind_key("custom", TOKEN, ROOT)),
                                  ("unregistered", TOKEN)):
                self.assertIsNone(ai.generate(provider, key, self.post, "text")[0])
            send.assert_not_called()

    def test_custom_dns_all_addresses_must_be_public_and_tls_host_is_preserved(self):
        def record(ip):
            if ":" in ip:
                return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, 443, 0, 0))
            return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
        public = record("8.8.8.8")
        key = catalog.bind_key("custom", TOKEN, ROOT)
        for addr in ("127.0.0.1", "192.168.1.2", "169.254.169.254", "::1", "ff02::1", "fe80::1",
                     "100.64.0.1", "::ffff:127.0.0.1", "168.63.129.16", "2002:7f00:1::"):
            with patch.object(socket, "getaddrinfo", return_value=[public, record(addr)]), \
                    patch.object(socket, "socket") as connect:
                self.assertIsNone(ai.generate("custom", key, self.post, "text")[0])
                connect.assert_not_called()
        with patch.object(socket, "getaddrinfo", return_value=[public]) as dns, \
                patch.object(socket, "socket") as sock, patch("ssl.SSLContext.wrap_socket") as tls, \
                patch.object(ai.http.client.HTTPSConnection, "getresponse") as response:
            response.return_value.__enter__.return_value.status = 307
            self.assertIn("跳转", ai.generate("custom", key, self.post, "text")[1])
            dns.assert_called_once_with("one.example.com", 443, type=socket.SOCK_STREAM)
            sock.return_value.connect.assert_called_once_with(public[-1])
            self.assertEqual(tls.call_args.kwargs["server_hostname"], "one.example.com")
            response.assert_called_once()

    def test_old_desktop_never_borrows_a_web_only_credential(self):
        tracker = legacy.tracker_module()
        with patch.object(tracker, "_parse_env_file", return_value={"SPARK_AI_API_KEY": TOKEN}), \
                patch.object(tracker, "_write_env_values") as write:
            self.assertFalse(tracker.get_ai_api_key("openai"))
            self.assertFalse(tracker.get_ai_api_key("custom"))
            with self.assertRaises(ValueError):
                tracker.set_ai_api_key("other", "custom_messages")
            write.assert_not_called()

    def test_builtin_uses_nonredirecting_opener_and_returns_timeout_before_proxy_limit(self):
        with patch.object(ai, "build_opener") as opener, ai_usage.operation("reply_draft"):
            opener.return_value.open.return_value = result(CHAT)
            self.assertEqual(ai.generate("siliconflow", TOKEN, self.post, timeout=120), ("收到", None))
            opener.assert_called_once_with(ai._NoRedirect)
            call = opener.return_value.open.call_args
            self.assertLessEqual(call.kwargs["timeout"], 110)
            self.assertTrue(json.loads(call.args[0].data)["stream"])
            self.assertIsNone(ai._NoRedirect().redirect_request(call.args[0], None, 302, "", {}, ROOT))

    def test_forum_extraction_uses_custom_messages_and_separate_system_prompt(self):
        key = catalog.bind_key("custom_messages", TOKEN, ROOT)
        answer = dict(MSG, content=[dict(type="text", text='{"status":"observed"}')])
        with patch("spark_web.legacy.ai_credentials", return_value=("custom_messages", key, "other")), \
                patch.object(ai, "_open", return_value=result(answer)) as send:
            self.assertEqual(forum.ai_json(self.post), {"status": "observed"})
            request = send.call_args.args[0]
            self.assertEqual(request.full_url, ROOT + "/messages")
            self.assertIn("JSON", json.loads(request.data)["system"])


class MemberRouting(personal.PersonalFixture):
    def test_four_members_public_post_translation_without_cross_account_retry(self):
        with self.app.store.transaction() as db:
            db.execute("UPDATE users SET role='operator'")
        material = fixtures.seedsong()
        for role, provider in zip(server.WALLET_BINDINGS, ["siliconflow", "custom", "custom_messages", "custom_responses"],
                                  strict=True):
            base = ROOT if provider.startswith("custom") else ""
            token = TOKEN + role
            payload = dict(provider=provider, enabled=True, model=role, base_url=base, api_key=token)
            self.assertEqual(self.app.call(payload, path=personal.PERSONAL, role=role)[0], 200)
            output = {"custom_messages": MSG, "custom_responses": RESP}.get(provider, CHAT)
            for success in (False, True):
                with patch.object(ai, "_open", side_effect=[result(output) if success else TimeoutError(token)]) as send:
                    code, answer = self.app.call(dict(text=material), path=personal.TRANSLATE, role=role)
                    send.assert_called_once()
                    request = send.call_args.args[0]
                    self.assertIn(token, dict(request.header_items()).get("X-api-key") or request.get_header("Authorization"))
                    self.assertNotIn(token, str(answer))
                    if success:
                        self.assertEqual((code, answer.get("content")), (200, "收到"))
                    else:
                        self.assertGreaterEqual(code, 400)
                        self.assertIn("我的 AI 服务", answer["error"])
                        self.assertIn("超时", answer["error"])
        self.assertEqual(self.app.store.query("SELECT * FROM review_drafts"), [])
