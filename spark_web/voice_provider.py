"""Opt-in Gemini transcription. Only this server talks to the upstream service.

Each stream belongs to one authenticated session. Incoming PCM is sequenced,
final text is acknowledged separately, so a lost HTTP reply can be retried.
No audio files, keys or transcripts are logged or written to the database.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import threading
import time
from collections import deque
from itertools import chain, islice
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import setting

LIVE_URL = ("wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
FILE_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_REQUEST_BYTES = 4 * ((MAX_FILE_BYTES + 2) // 3) + 128_000
PCM_PER_SEC = 32_000  # 16 kHz, mono, signed 16-bit little endian
IDLE_SECONDS = 25
ROTATE_SECONDS = 540
STOP_SECONDS = 580
RETRY_SECONDS = 20
_FILE_MIME = {"audio/wav", "audio/webm", "audio/mpeg", "audio/mp3", "audio/m4a",
              "audio/aac", "audio/ogg", "audio/flac", "audio/aiff", "audio/opus"}
_MIME_ALIASES = {"audio/mp4": "audio/m4a", "audio/x-m4a": "audio/m4a",
                 "audio/x-wav": "audio/wav", "audio/x-flac": "audio/flac"}
_LOCK = threading.Lock()
_STREAMS = {}
_STARTS = deque()
_FILES = deque()
_FILE_SLOTS = threading.BoundedSemaphore(2)
# Websocket debug logs can contain credentials and meeting audio.
_QUIET = logging.Logger("spark-gemini-live")
_QUIET.disabled = True


def _connector():
    try:
        from websockets.asyncio.client import connect  # websockets >= 14
    except ImportError:
        return None
    return connect


def _key():
    return setting("SPARK_GEMINI_TRANSCRIBE_KEY")


def status():
    enabled = bool(_key())
    live = enabled and _connector() is not None
    return {"provider": "gemini", "live": live, "file": enabled, "max_file_bytes": MAX_FILE_BYTES,
            "reason": "" if live else "缺少 websockets 依赖" if enabled else "未配置 Gemini 转写密钥"}


def _vocabulary(data, words):
    extras = data.get("vocabulary", [])
    if not isinstance(extras, list) or len(extras) > 100 or not all(isinstance(s, str) for s in extras):
        raise ValueError("请提供不超过 100 个自定义热词。")
    terms = {}
    for word in chain(extras, islice(words, 2000)):
        term = " ".join(word.split()) if isinstance(word, str) else ""
        if 0 < len(term) <= 80:
            terms.setdefault(term.casefold(), term)
            if len(terms) == 1000:
                break
    return list(terms.values())


def _audio_length(value, limit):
    if not isinstance(value, str) or not value or len(value) > 4 * ((limit + 2) // 3):
        raise ValueError("语音为空或超出大小限制。")
    try:
        size = len(base64.b64decode(value, validate=True))
    except ValueError:
        raise ValueError("语音编码无效。") from None
    if not 0 < size <= limit:
        raise ValueError("语音为空或超出大小限制。")
    return size


def _rate_limit(queue, limit):
    now = time.monotonic()
    with _LOCK:
        while queue and queue[0] < now - 60:
            queue.popleft()
        if len(queue) >= limit:
            raise ValueError("发起转写过于频繁，请稍后再试。")
        queue.append(now)


def _failure(code):
    if code == 429:
        return "Gemini 转写额度不足或请求过于频繁，请稍后再试。"
    if code in (401, 403):
        return "Gemini 拒绝了转写请求，请管理员检查密钥及服务权限。"
    return "Gemini 转写未完成，请检查网络、输入及服务状态。"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _recording(key, data, terms):
    mime = data.get("mime_type")
    if not isinstance(mime, str):
        raise ValueError("缺少音频类型。")
    mime = mime.partition(";")[0].strip().lower()
    mime = _MIME_ALIASES.get(mime, mime)
    if mime not in _FILE_MIME:
        raise ValueError("不支持此音频格式，请选择 WAV、WebM、MP3 等音频文件。")
    if not _FILE_SLOTS.acquire(blocking=False):
        raise ValueError("已有录音正在转写，请稍后再试。")
    try:
        _audio_length(data.get("audio"), MAX_FILE_BYTES)
        _rate_limit(_FILES, 8)
        body = {"model": "gemini-transcribe-1", "store": False,
                "input": [{"type": "audio", "data": data["audio"], "mime_type": mime}],
                "generation_config": {"transcription_config": {
                    "language_codes": [], "custom_vocabulary": terms, "mode": {"type": "verbatim"}}}}
        try:
            request = Request(FILE_URL, data=json.dumps(body).encode(),
                              headers={"Content-Type": "application/json", "x-goog-api-key": key})
            with build_opener(_NoRedirect()).open(request, timeout=100) as response:
                result = json.loads(response.read(4 * 1024 * 1024))
            if result.get("error") or result.get("status") not in (None, "completed"):
                raise RuntimeError()
            text = "".join(part["text"] for step in result.get("steps", [])
                           if step.get("type") == "model_output" for part in step.get("content", [])
                           if part.get("type") == "text").strip()
        except HTTPError as exc:
            exc.close()
            raise ValueError(_failure(exc.code)) from None
        except Exception:
            raise ValueError(_failure(None)) from None
        if not text:
            raise ValueError("未识别到语音，请检查音量或换用其他音频。")
        return {"text": text}
    finally:
        _FILE_SLOTS.release()


class _Stream:
    """One short-lived, bounded connection servicing one microphone."""
    def __init__(self, owner):
        self.owner = owner
        self.id = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.connected = threading.Event()
        self.done = threading.Event()
        self.started = self.last_audio = time.monotonic()
        self.pending = deque()
        self.total_bytes = self.seq = self.ordinal = 0
        self.finals = []
        self.interim = self.error = ""
        self.finishing = False

    def request(self, data):
        ack = data.get("ack", 0)
        kind = data["action"]
        with self.lock:
            if type(ack) is not int or not 0 <= ack <= self.ordinal:
                raise ValueError("转写确认序号无效。")
            if kind == "chunk" and not self.done.is_set():
                self._enqueue(data)
            if kind == "finish":
                self.finishing = True
        if kind == "finish" and not self.done.wait(8):
            raise ValueError("等待最后一句转写超时，请核对发言。")
        with self.lock:
            self.finals = [item for item in self.finals if item["id"] > ack]
            return {"stream_id": self.id, "finals": list(self.finals), "interim": self.interim,
                    "rotate": time.monotonic() - self.started >= ROTATE_SECONDS,
                    "closed": self.done.is_set(), **({"error": self.error} if self.error else {})}

    def _enqueue(self, data):
        seq = data.get("seq")
        if type(seq) is not int or seq < 0 or seq > self.seq or self.finishing:
            raise ValueError("语音片段顺序错误或会话已结束。")
        if seq < self.seq:  # Acknowledgement lost; never re-send PCM.
            return
        size = _audio_length(data.get("audio"), PCM_PER_SEC * 2)
        now = time.monotonic()
        if size % 2:
            raise ValueError("PCM 采样长度无效。")
        if len(self.pending) >= 48 or self.total_bytes + size > (12 + now - self.started) * PCM_PER_SEC:
            raise ValueError("语音传输过快或服务拥堵，请暂停后再试。")
        self.seq += 1
        self.total_bytes += size
        self.last_audio = now
        self.pending.append(data["audio"])

    def _receive(self, packet):
        if "error" in packet:
            self.error = _failure(packet["error"].get("code"))
            return
        content = packet.get("serverContent") or {}
        with self.lock:
            if "interimInputTranscription" in content:
                self.interim = content["interimInputTranscription"].get("text", "")
            if "inputTranscription" in content:
                final = content["inputTranscription"].get("text", "")
                self.interim = ""
                if final.strip():
                    size = len(final) + sum(len(item["text"]) for item in self.finals)
                    if len(self.finals) >= 128 or size > 40_000:
                        self.error = "未确认的转写内容过多，请重新连接。"
                        return
                    self.ordinal += 1
                    self.finals.append({"id": self.ordinal, "text": final})

    async def _exchange(self, ws):
        sent_end = 0
        while not self.error:
            now = time.monotonic()
            if now - self.last_audio > IDLE_SECONDS or now - self.started >= STOP_SECONDS:
                self.error = "转写会话已到期，请重新开启麦克风。"
                return
            with self.lock:
                audio = self.pending.popleft() if self.pending else None
                finish = self.finishing and not audio
            if audio:
                message = {"audio": {"mimeType": "audio/pcm;rate=16000", "data": audio}}
                await asyncio.wait_for(ws.send(json.dumps({"realtimeInput": message})), timeout=3)
            elif finish and not sent_end:
                await asyncio.wait_for(ws.send('{"realtimeInput":{"audioStreamEnd":true}}'), timeout=2)
                sent_end = time.monotonic()
            elif sent_end and now - sent_end > (3.0 if self.interim or not self.ordinal else 1.0):
                if self.interim:
                    self.error = "最后一句未能确认，请检查转写内容。"
                return
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.05)
            except asyncio.TimeoutError:
                continue
            except Exception as exc:
                # A clean remote close after audioStreamEnd can precede our grace timer.
                if sent_end and not self.interim and getattr(getattr(exc, "rcvd", None), "code", None) == 1000:
                    return
                raise
            self._receive(json.loads(raw))

    async def _run(self, connect, key, terms):
        async with connect(LIVE_URL, additional_headers={"x-goog-api-key": key},
                           compression=None, max_size=256_000, max_queue=16,
                           logger=_QUIET, open_timeout=8, close_timeout=1) as ws:
            setup = {"model": "models/gemini-transcribe-live-1",
                     "generationConfig": {"responseModalities": ["TEXT"]},
                     "inputAudioTranscription": {"languageCodes": [], "mode": "VERBATIM",
                                                 "customVocabulary": terms}}
            await asyncio.wait_for(ws.send(json.dumps({"setup": setup})), timeout=2)
            response = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            if "setupComplete" not in response:
                self.error = _failure((response.get("error") or {}).get("code"))
                return
            self.connected.set()
            await self._exchange(ws)

    def drive(self, connect, key, terms):
        try:
            asyncio.run(self._run(connect, key, terms))
        except Exception as exc:
            self.error = _failure(getattr(getattr(exc, "response", None), "status_code", None))
        finally:
            with self.lock:
                self.pending.clear()
                self.done.set()
                self.connected.set()
            # Leave unacknowledged final text available only for a short HTTP retry.
            timer = threading.Timer(RETRY_SECONDS, self._expire)
            timer.daemon = True
            timer.start()

    def _expire(self):
        with _LOCK:
            _STREAMS.pop(self.id, None)


def _start(owner, key, terms):
    connect = _connector()
    if connect is None:
        raise ValueError("实时转写需要安装 websockets 14 或更高版本。")
    stream = _Stream(owner)
    with _LOCK:
        active = [s for s in _STREAMS.values() if not s.done.is_set()]
        own = [s for s in active if s.owner == owner]
        # During a card transition the previous utterance can still be draining
        # local buffered PCM when the next utterance begins.
        if len(active) >= 8 or len(own) >= 2:
            raise ValueError("已有实时转写在进行，请先关闭原麦克风。")
        _STREAMS[stream.id] = stream
    try:
        _rate_limit(_STARTS, 60)
        threading.Thread(target=stream.drive, args=(connect, key, terms), daemon=True).start()
    except Exception:
        stream._expire()
        raise
    if not stream.connected.wait(17) or stream.error:
        stream.finishing = True
        raise ValueError(stream.error or _failure(None))
    return {"stream_id": stream.id}


def action(owner, data, vocabulary=()):
    """POST /api/voice. Caller supplies the member + session, never from the body."""
    if not owner or not isinstance(data, dict):
        raise ValueError("无效的转写请求。")
    kind = data.get("action")
    if kind in ("start", "file"):
        key = _key()
        if not key:
            raise ValueError("未配置 Gemini 转写密钥。")
        terms = _vocabulary(data, vocabulary)
        if kind == "file":
            return _recording(key, data, terms)
        return _start(owner, key, terms)
    stream_id = data.get("stream_id")
    if kind not in ("chunk", "poll", "finish") or not isinstance(stream_id, str):
        raise ValueError("无效的转写请求。")
    with _LOCK:
        stream = _STREAMS.get(stream_id)
    if not stream or stream.owner != owner:
        raise ValueError("转写会话不存在或已结束。")
    return stream.request(data)
