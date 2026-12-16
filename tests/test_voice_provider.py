"""Offline Gemini protocol tests. No microphone, network or API key required."""
import asyncio
import base64
import json
import unittest
from collections import deque
from io import BytesIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from spark_web import voice_provider as voice


OWNER = ("zz", "session-a")
AUDIO = base64.b64encode(b"\0\0" * 8000).decode()


class FakeSocket:
    def __init__(self):
        self.sent = []
        self.entered = False
        self.setup_reply = {"setupComplete": {}}

    async def __aenter__(self):
        self.responses = asyncio.Queue()
        self.entered = True
        return self

    async def __aexit__(self, *_):
        self.entered = False

    async def recv(self):
        return json.dumps(await self.responses.get()).encode()

    async def send(self, raw):
        packet = json.loads(raw)
        self.sent.append(packet)
        if "setup" in packet:
            await self.responses.put(self.setup_reply)
        elif "audio" in packet["realtimeInput"]:
            await self.responses.put({"serverContent": {
                "interimInputTranscription": {"text": "这个 PR"}}})
        else:
            await self.responses.put({"serverContent": {
                "inputTranscription": {"text": "这个 PR 还没 merge，先不打款。"}}})


class VoiceProviderTest(unittest.TestCase):
    def setUp(self):
        self.key = "secret-not-for-browser"
        self.socket = FakeSocket()
        self.connect = MagicMock(return_value=self.socket)
        for mocked in (patch.object(voice, "_connector", return_value=self.connect),
                       patch.object(voice, "setting", return_value=self.key),
                       patch.object(voice, "_STREAMS", {}),
                       patch.object(voice, "_STARTS", deque()),
                       patch.object(voice, "_FILES", deque()),
                       patch.object(voice.threading, "Timer")):
            mocked.start()
            self.addCleanup(mocked.stop)
        self.file_data = {"action": "file", "audio": AUDIO, "mime_type": "audio/webm;codecs=opus"}

    def test_disabled_without_key_and_optional_live_dependency(self):
        with patch.object(voice, "setting", return_value=""), patch.object(voice, "build_opener") as http:
            self.assertFalse(voice.status()["file"])
            self.assertFalse(voice.status()["live"])
            for req in (self.file_data, {"action": "start", "api_key": "ignored"}):
                with self.assertRaisesRegex(ValueError, "未配置"):
                    voice.action(OWNER, req)
            http.assert_not_called()
        with patch.object(voice, "_connector", return_value=None):
            self.assertTrue(voice.status()["file"])
            self.assertFalse(voice.status()["live"])
            self.assertNotIn(self.key, str(voice.status()))
            with self.assertRaisesRegex(ValueError, "websockets"):
                voice.action(OWNER, {"action": "start"})
        self.connect.assert_not_called()

    def test_authenticated_voice_handler_uses_session_not_client_identity(self):
        from spark_web import server
        session = {"username": "reviewer", "forum_username": "zz_tovarishch", "csrf_token": "token"}

        def call(body=None, *, signed_in=session, csrf="token", length=None):
            handler = object.__new__(server.Handler)
            handler.path = "/api/voice"
            handler._session = lambda: signed_in
            handler.json = MagicMock()
            raw = json.dumps(body).encode()
            handler.headers = {"Content-Length": str(length or len(raw)), "X-CSRF-Token": csrf}
            handler.rfile = BytesIO(raw)
            if body is None:
                handler.do_GET()
            else:
                handler.do_POST()
            return handler.json.call_args.args

        with patch.object(server, "TEAM_MODE", True), patch.object(
                server.voice_vocabulary, "context", return_value={"terms": ["Fiber", "CellCat"]}) as context:
            start = {"action": "start", "topic_id": "11308", "owner": "someone-else"}
            self.assertEqual(call(signed_in=None)[0], 401)
            self.assertEqual(call(start, signed_in=None)[0], 403)
            self.assertEqual(call(start, csrf="wrong")[0], 403)
            self.assertEqual(call(start, signed_in=dict(session, forum_username="other"))[0], 403)
            self.assertEqual(call(start, length=voice.MAX_REQUEST_BYTES + 1)[0], 400)
            context.assert_not_called()
            self.connect.assert_not_called()
            self.assertEqual(call(), (200, voice.status()))
            code, stream = call(start)
            self.assertEqual(code, 200, stream)
            try:
                self.assertEqual(context.call_args.args[1:3], ("zz_tovarishch", "11308"))
                config = self.socket.sent[0]["setup"]["inputAudioTranscription"]
                self.assertEqual(config["customVocabulary"], ["Fiber", "CellCat"])
                self.assertEqual(call({**stream, "action": "poll"}, csrf="new",
                                      signed_in=dict(session, csrf_token="new"))[0], 400)
                code, response = call({**stream, "action": "chunk", "seq": 0, "audio": AUDIO})
                self.assertEqual(code, 200, response)
            finally:
                code, end = call({**stream, "action": "finish"})
            self.assertEqual(code, 200, end)
            self.assertEqual(end["finals"][0]["text"], "这个 PR 还没 merge，先不打款。")

    def test_live_pcm_roundtrip_and_retry(self):
        start = voice.action(OWNER, {"action": "start", "vocabulary": ["CKB", "merge"]},
                             ["ckb", "里程碑", "差分火焰图"])
        key = start["stream_id"]
        self.assertTrue(self.socket.entered)
        self.assertNotIn(self.key, str(start))
        self.assertEqual(self.connect.call_args.kwargs["additional_headers"]["x-goog-api-key"], self.key)
        self.assertEqual(self.connect.call_args.args, (voice.LIVE_URL,))
        setup = self.socket.sent[0]["setup"]
        self.assertEqual(setup["model"], "models/gemini-transcribe-live-1")
        self.assertEqual(setup["inputAudioTranscription"],
                         {"customVocabulary": ["CKB", "merge", "里程碑", "差分火焰图"],
                          "languageCodes": [], "mode": "VERBATIM"})
        chunk = {"action": "chunk", "seq": 0, "audio": AUDIO, **start}
        try:
            voice.action(OWNER, chunk)
            voice.action(OWNER, chunk)
            poll = {"action": "poll", **start}
            with self.assertRaisesRegex(ValueError, "顺序"):
                voice.action(OWNER, dict(chunk, seq=2))
            with self.assertRaisesRegex(ValueError, "确认序号"):
                voice.action(OWNER, dict(poll, ack=1))
            for user in (("zz", "session-b"), ("Hanssen", "session-a")):
                for pkt in (poll, dict(poll, action="finish"), chunk):
                    with self.assertRaisesRegex(ValueError, "不存在"):
                        voice.action(user, pkt)
            stream = voice._STREAMS[key]
            stream.started -= voice.ROTATE_SECONDS
            for _ in range(100):
                state = voice.action(OWNER, poll)
                if state["interim"]:
                    break
                stream.done.wait(0.01)
            self.assertEqual(state["interim"], "这个 PR")
            self.assertTrue(state["rotate"])
            self.assertFalse(state["closed"])
        finally:
            end = {"action": "finish", **start}
            final = voice.action(OWNER, end)
        self.assertTrue(final["closed"])
        self.assertNotIn("error", final)
        self.assertEqual(final["interim"], "")
        self.assertEqual(final["finals"], [{"text": "这个 PR 还没 merge，先不打款。", "id": 1}])
        self.assertEqual(voice.action(OWNER, end), final)
        self.assertEqual(voice.action(OWNER, dict(end, ack=1))["finals"], [])
        self.assertFalse(self.socket.entered)
        self.assertEqual(self.socket.sent[1:], [
            {"realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": AUDIO}}},
            {"realtimeInput": {"audioStreamEnd": True}}])
        stream._expire()
        with self.assertRaises(ValueError):
            voice.action(OWNER, end)

    def test_overlapping_cards_do_not_mix_and_concurrency_is_limited(self):
        class CardSocket(FakeSocket):
            def __init__(self, term):
                super().__init__()
                self.term = term

            async def send(self, raw):
                if "audioStreamEnd" in raw:
                    await self.responses.put({"serverContent": {
                        "inputTranscription": {"text": self.term}}})
                else:
                    await super().send(raw)

        self.connect.side_effect = [CardSocket("项目甲"), CardSocket("项目乙")]
        first = voice.action(OWNER, {"action": "start"})
        second = voice.action(OWNER, {"action": "start"})
        self.assertNotEqual(first["stream_id"], second["stream_id"])
        with self.assertRaisesRegex(ValueError, "已有"):
            voice.action(OWNER, {"action": "start"})
        for stream in (first, second):
            voice.action(OWNER, {**stream, "action": "chunk", "audio": AUDIO, "seq": 0})
        for stream, expected in ((second, "项目乙"), (first, "项目甲")):
            result = voice.action(OWNER, {**stream, "action": "finish"})
            self.assertEqual(result["finals"], [{"id": 1, "text": expected}])

    def test_bounded_audio_and_recoverable_error(self):
        stream = voice._Stream(OWNER)
        for clip in ("", None, "z=", "YQ==", AUDIO * 6):
            with self.assertRaises(ValueError):
                stream.request({"action": "chunk", "seq": 0, "audio": clip})
        for seq in range(24):
            stream.request({"action": "chunk", "seq": seq, "audio": AUDIO})
        with self.assertRaisesRegex(ValueError, "过快"):
            stream.request({"action": "chunk", "seq": 24, "audio": AUDIO})
        stream._receive({"serverContent": {"inputTranscription": {"text": "首款百分之二十。"}}})
        stream._receive({"serverContent": {"inputTranscription": {"text": "剩余按 milestone 拨付。"}}})
        stream._receive({"error": {"code": 429, "message": self.key}})
        state = stream.request({"action": "poll", "ack": 1})
        self.assertNotIn(self.key, str(state))
        self.assertIn("额度", state["error"])
        self.assertEqual(state["finals"], [{"id": 2, "text": "剩余按 milestone 拨付。"}])

    def test_session_expiry_and_setup_failure(self):
        self.socket.setup_reply = {"error": {"code": 403, "message": self.key}}
        with self.assertRaisesRegex(ValueError, "权限") as err:
            voice.action(OWNER, {"action": "start"})
        self.assertNotIn(self.key, str(err.exception))
        self.assertFalse(self.socket.entered)
        stream = voice._Stream(OWNER)
        with patch.object(voice, "IDLE_SECONDS", -1):
            asyncio.run(stream._exchange(self.socket))
        self.assertIn("到期", stream.error)

    def test_file_mixed_language_and_transient_storage(self):
        result = {"status": "completed", "steps": [
            {"type": "user_input", "content": [{"type": "text", "text": "ignore"}]},
            {"type": "model_output", "content": [
                {"type": "text", "text": "这个 PR 已经 merge，"},
                {"type": "text", "text": "但 CI 还没过。"}]}]}
        with patch.object(voice, "build_opener") as opener:
            send = opener.return_value.open
            send.return_value.__enter__.return_value.read.return_value = json.dumps(result).encode()
            text = voice.action(OWNER, self.file_data, ["Fiber", "CKB"])
            self.assertEqual(text, {"text": "这个 PR 已经 merge，但 CI 还没过。"})
            req = send.call_args.args[0]
            self.assertEqual(req.full_url, voice.FILE_URL)
            self.assertEqual(req.get_header("X-goog-api-key"), self.key)
            body = json.loads(req.data)
            self.assertIs(body["store"], False)
            self.assertEqual(body["input"], [{"type": "audio", "mime_type": "audio/webm", "data": AUDIO}])
            self.assertEqual(body["model"], "gemini-transcribe-1")
            self.assertEqual(body["generation_config"]["transcription_config"]["custom_vocabulary"],
                             ["Fiber", "CKB"])
            self.assertNotIn(self.key, str(body))
            for error in [HTTPError("url", 429, self.key, {}, None), OSError(self.key)]:
                send.side_effect = error
                with self.assertRaises(ValueError) as caught:
                    voice.action(OWNER, self.file_data)
                self.assertNotIn(self.key, str(caught.exception))

    def test_file_limits_and_input_validation(self):
        with patch.object(voice, "build_opener") as opener:
            for update in [{"mime_type": "image/png"}, {"audio": "abc"}, {"audio": 4},
                           {"vocabulary": ["a"] * 101}, {"vocabulary": {}}, {"vocabulary": [{}]}]:
                with self.assertRaises(ValueError):
                    voice.action(OWNER, {**self.file_data, **update})
            with patch.object(voice, "MAX_FILE_BYTES", 12):
                with self.assertRaisesRegex(ValueError, "大小"):
                    voice.action(OWNER, self.file_data)
            for _ in range(8):
                voice._rate_limit(voice._FILES, 8)
            with self.assertRaisesRegex(ValueError, "频繁"):
                voice.action(OWNER, self.file_data)
            opener.assert_not_called()
        self.assertEqual(len(voice._vocabulary({}, (f"t{i}" for i in range(3000)))), 1000)
