"""Single-shot text generation. No provider retries, redirects, raw error bodies or partial drafts."""
from contextlib import contextmanager
import http.client
import ipaddress
import json
import socket
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlsplit

from . import ai_providers, ai_usage, personal_ai

_MAX_BYTES = 8 * 1024 * 1024
_UNFINISHED = "AI 输出未完整结束，请检查模型输出上限或稍后重试"
_INVALID = "AI 返回格式异常，请核对协议、模型和接口地址"


class _Failure(Exception):
    """Only fixed, safe messages may be returned to the client."""


def _public_address(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise _Failure("无法解析 AI 服务地址，请检查域名")
    for family, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if (family not in (socket.AF_INET, socket.AF_INET6) or not ip.is_global
                or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local
                or ip.is_unspecified or ip.is_private or address[1] != 443
                or str(ip) == "168.63.129.16"  # Azure host virtual IP
                or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo
                                         or ip.is_site_local or address[3]))):
            raise _Failure("自定义 AI 地址必须只解析到公网 IP")
    return next((item for item in addresses if item[0] == socket.AF_INET), addresses[0])


def _connect_to(address):
    def connect(_host_port, timeout, source_address=None):
        family, kind, proto, _, sockaddr = address
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(sockaddr)
            return sock
        except BaseException:
            sock.close()
            raise
    return connect


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@contextmanager
def _open(request, *, custom, deadline):
    """One HTTPS POST. Pin validated DNS answers without replacing TLS SNI or Host."""
    if not custom:
        # Keep system proxy support for official endpoints, including the Windows launcher.
        with build_opener(_NoRedirect).open(request, timeout=_remaining(deadline)) as response:
            yield response
        return
    url = urlsplit(request.full_url)
    conn = http.client.HTTPSConnection(url.hostname, timeout=min(15, _remaining(deadline)))
    try:
        conn._create_connection = _connect_to(_public_address(url.hostname))
        conn.connect()
        conn.sock.settimeout(_remaining(deadline))
        conn.request("POST", url.path, body=request.data, headers=dict(request.header_items()))
        with conn.getresponse() as response:
            if not 200 <= response.status < 300:
                raise HTTPError(request.full_url, response.status, "", {}, None)
            yield response
    finally:
        conn.close()


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _read(response, deadline):
    """Bound memory, total elapsed time and stalls between packets, including SSE heartbeats."""
    sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
    received = 0
    while True:
        remaining = _remaining(deadline)
        if sock is not None and sock.fileno() >= 0:
            sock.settimeout(min(45, remaining) if received else remaining)
        block = response.read1(65536)
        _remaining(deadline)
        if not block:
            if getattr(response, "length", None):
                raise _Failure(_UNFINISHED)
            break
        received += len(block)
        if received > _MAX_BYTES:
            raise _Failure("AI 返回内容过大，请缩短材料或更换模型")
        yield block


def _events(blocks):
    pending = bytearray()
    for block in blocks:
        pending.extend(block)
        while (index := pending.find(b"\n")) >= 0:
            line = bytes(pending[:index]).strip()
            del pending[:index + 1]
            if line.startswith(b"data:"):
                yield line[5:].strip()
    if pending.startswith(b"data:"):
        yield bytes(pending[5:]).strip()


def _text(parts, kind):
    return "".join(part["text"] for part in parts if part.get("type") == kind)


def _complete(data, protocol):
    if data.get("error"):
        raise _Failure("AI 服务返回错误，请检查当前模型和账户状态")
    if protocol == "responses":
        if data.get("status") != "completed":
            raise _Failure(_UNFINISHED)
        return "".join(_text(item["content"], "output_text")
                       for item in data["output"] if item["type"] == "message")
    if protocol == "messages":
        if data.get("stop_reason") not in ("end_turn", "stop_sequence"):
            raise _Failure(_UNFINISHED)
        return _text(data["content"], "text")
    choice = data["choices"][0]
    if choice.get("finish_reason") not in (None, "stop") or choice["message"].get("refusal"):
        raise _Failure(_UNFINISHED)
    return choice["message"]["content"]


def _stream(blocks, protocol):
    chunks, info, stopped = [], {}, False
    for line in _events(blocks):
        if not line:
            continue
        if line == b"[DONE]":
            if protocol == "chat" and stopped:
                return "".join(chunks), info
            break
        item = json.loads(line)
        event = item.get("type")
        if item.get("error") or event in ("error", "response.failed", "response.incomplete"):
            break
        if item.get("usage"):
            info["usage"] = item["usage"]
        if protocol == "chat" and item.get("choices"):
            choice = item["choices"][0]
            if choice.get("finish_reason") not in (None, "stop") or stopped:
                break
            delta = choice.get("delta") or {}
            if delta.get("refusal") or delta.get("tool_calls"):
                break
            chunks.append(delta.get("content") or "")
            stopped = choice.get("finish_reason") == "stop"
        elif protocol == "responses" and event == "response.completed":
            data = item["response"]
            return _complete(data, protocol), data
        elif protocol == "messages":
            delta = item.get("delta") or {}
            if event == "content_block_delta" and delta.get("type") == "text_delta":
                chunks.append(delta["text"])
            elif event == "message_delta":
                stopped = delta.get("stop_reason") in ("end_turn", "stop_sequence")
            elif event == "message_stop" and stopped:
                return "".join(chunks), info
    raise _Failure(_UNFINISHED)


def _request(url, protocol, key, model, prompt, system, stream, probe):
    headers = {"Content-Type": "application/json"}
    payload = dict(model=model)
    if stream:
        payload["stream"] = True
    if protocol == "responses":
        payload.update(input=prompt, store=False)
        if system:
            payload["instructions"] = system
        if probe:
            payload["max_output_tokens"] = 64
    else:
        payload["messages"] = [dict(role="user", content=prompt)]
        if protocol == "messages":
            payload["max_tokens"] = 64 if probe else 4096
            if system:
                payload["system"] = system
        else:
            if system:
                payload["messages"].insert(0, dict(role="system", content=system))
            if probe:
                param = "max_completion_tokens" if urlsplit(url).hostname == "api.openai.com" else "max_tokens"
                payload[param] = 64
    if protocol == "messages":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + key
    return Request(url, data=json.dumps(payload, ensure_ascii=False).encode(), headers=headers, method="POST")


def _status(code):
    if code in (401, 403):
        return f"AI 认证失败 ({code})。请核对该服务商的密钥和访问权限。无需重新登录工作台。"
    if code == 429:
        return "AI 请求受限 (429)，请核对额度或稍后再试"
    if code in (400, 404, 422):
        return f"AI 请求被拒绝 ({code})，请核对模型 ID、接口路径和协议"
    if 300 <= code < 400:
        return "AI 接口发生跳转，已停止请求，请填写最终 API 地址"
    return f"AI 服务暂不可用 ({code})，请检查服务状态和额度"


def generate(provider, api_key, prompt, model=None, timeout=90, *, system="", probe_scope=None):
    if not api_key:
        return None, "API Key 未设置"
    try:
        label, protocol, root, _ = ai_providers.service(provider)
        url = ai_providers.endpoint(provider, api_key)
        model, _ = ai_providers.validate(provider, "" if model is None else model, getattr(api_key, "base_url", ""))
        key = personal_ai.normalize_api_key(api_key)
        scope = probe_scope or ("personal" if personal_ai.credentials() else "shared")
    except (RuntimeError, ValueError) as exc:
        return None, str(exc)
    started = time.monotonic()
    section = "我的 AI 服务" if scope == "personal" else "共用 AI 服务"
    operation = "connection_test" if probe_scope else ai_usage.current_operation()
    # Allow time for the application to report a provider timeout through the
    # proxy. Custom APIs need only support regular JSON, even for long drafts.
    draft = operation == "reply_draft"
    deadline = started + (110 if draft and timeout == 120 else timeout)
    stream = draft and bool(root)
    try:
        request = _request(url, protocol, key, model, prompt, system, stream, bool(probe_scope))
        with _open(request, custom=not root, deadline=deadline) as response:
            blocks = _read(response, deadline)
            headers = getattr(response, "headers", {})
            if "text/event-stream" in headers.get("Content-Type", "").lower():
                content, data = _stream(blocks, protocol)
            else:
                data = json.loads(b"".join(blocks))
                content = _complete(data, protocol)
        if not isinstance(content, str) or not content.strip():
            raise _Failure("API 返回了空内容，请核对模型是否支持文本回复")
        if key in content:
            raise _Failure("AI 返回内容异常，已停止处理")
        if not probe_scope:
            ai_usage.record(data, provider, model, prompt)
        return content, None
    except HTTPError as exc:
        exc.close()
        error, kind = _status(exc.code), f"http_{exc.code}"
    except TimeoutError:
        hint = "请先核对审阅队列，再单项重试或换用更快的模型" if draft else "请检查服务状态或换用更快的模型"
        error, kind = "请求超时，未收到完整回复。" + hint, "timeout"
    except _Failure as exc:
        error, kind = str(exc), "invalid_output_or_endpoint"
    except (KeyError, ValueError, IndexError, TypeError, AttributeError):
        error, kind = _INVALID, "invalid_response"
    except Exception:
        error, kind = "AI 请求中断，请检查服务商和网络连接", "connection_error"
    elapsed = round((time.monotonic() - started) * 1000)
    ai_usage.failure(operation, provider, scope, kind, elapsed)
    return None, f"{label} {error}（{section} · {elapsed / 1000:.1f} 秒）"
