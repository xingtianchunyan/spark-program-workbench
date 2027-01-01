"""Text AI directory. Credentials never travel in the public catalog."""
import re
import time
from urllib.parse import urlsplit

# label, protocol, API root, suggested model IDs (editable)
_SERVICES = {
    "kimi": ("Kimi", "chat", "https://api.moonshot.cn/v1",
             ("moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k", "moonshot-v1-auto")),
    "siliconflow": ("Silicon Flow", "chat", "https://api.siliconflow.cn/v1",
                    ("deepseek-ai/DeepSeek-V3", "deepseek-ai/DeepSeek-V4-Flash", "deepseek-ai/DeepSeek-R1",
                     "Qwen/Qwen3.6-27B", "Qwen/Qwen3-235B-A22B", "Qwen/QwQ-32B", "Pro/moonshotai/Kimi-K2.6",
                     "Pro/Qwen/Qwen3-235B-A22B", "zai-org/GLM-5.2", "Pro/MiniMaxAI/MiniMax-M2.5")),
    "deepseek": ("DeepSeek", "chat", "https://api.deepseek.com", ("deepseek-flash", "deepseek-v4-pro")),
    "dashscope": ("阿里云百炼 · 北京", "chat", "https://dashscope.aliyuncs.com/compatible-mode/v1",
                  ("qwen-plus", "qwen-flash", "qwen-max")),
    "zhipu": ("智谱 GLM", "chat", "https://open.bigmodel.cn/api/paas/v4", ("glm-4.7", "glm-4.5-air")),
    "volcengine": ("火山方舟", "chat", "https://ark.cn-beijing.volces.com/api/v3", ()),
    "minimax": ("MiniMax · 国内", "chat", "https://api.minimax.cn/v1", ("MiniMax-M4", "MiniMax-M3.1-Flash")),
    "openai": ("OpenAI · Chat Completions", "chat", "https://api.openai.com/v1", ("gpt-4.1-mini", "gpt-4.1")),
    "openai_responses": ("OpenAI · Responses", "responses", "https://api.openai.com/v1", ("gpt-5-mini", "gpt-4.1")),
    "anthropic": ("Anthropic Claude", "messages", "https://api.anthropic.com/v1", ("claude-sonnet-4-6", "claude-opus-4-6")),
    "gemini": ("Google Gemini", "chat", "https://generativelanguage.googleapis.com/v1beta/openai", ()),
    "openrouter": ("OpenRouter", "chat", "https://openrouter.ai/api/v1", ("openai/gpt-4.1-mini",)),
    "groq": ("Groq", "chat", "https://api.groq.com/openai/v1", ("llama-3.3-70b-versatile",)),
    "mistral": ("Mistral", "chat", "https://api.mistral.ai/v1", ("mistral-small-latest", "mistral-large-latest")),
    "xai": ("xAI Grok", "responses", "https://api.grok.com/v1", ()),
    "custom": ("自定义 · Chat Completions", "chat", "", ()),
    "custom_responses": ("自定义 · Responses", "responses", "", ()),
    "custom_messages": ("自定义 · Anthropic Messages", "messages", "", ()),
}
_SUFFIX = {"chat": "/chat/completions", "responses": "/responses", "messages": "/messages"}


def catalog():
    return [dict(id=name, label=label, protocol=protocol, custom=not root, models=list(models))
            for name, (label, protocol, root, models) in _SERVICES.items()]


def service(provider):
    if not isinstance(provider, str) or provider not in _SERVICES:
        raise ValueError("请选择有效的 AI 服务商")
    return _SERVICES[provider]


def is_custom(provider):
    return not service(provider)[2]


def default_model(provider):
    models = service(provider)[3]
    return models[0] if models else ""


def key_name(provider):
    service(provider)
    return "SPARK_AI_API_KEY" if provider == "siliconflow" else f"SPARK_{provider.upper()}_API_KEY"


def _root(protocol, value):
    message = "请输入公网 HTTPS API 根地址，只允许域名、443 端口和普通路径"
    if (not isinstance(value, str) or len(value) > 512 or not value.isascii()
            or re.search(r"[^a-zA-Z0-9./_~:-]", value)):
        raise ValueError(message)
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        raise ValueError(message) from None
    if (parts.scheme != "https" or port not in (443, None) or parts.netloc.endswith(":")
            or "." not in host or len(host) > 253 or not host.rsplit(".", 1)[1].isalpha()
            or host.endswith((".local", ".localhost", ".internal", ".lan", ".home", ".arpa"))
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                   for label in host.split("."))
            or "//" in parts.path or ":" in parts.path
            or any(x in (".", "..") for x in parts.path.split("/"))):
        raise ValueError(message)
    path = parts.path.rstrip("/")
    for suffix in _SUFFIX.values():
        if path.endswith(suffix):
            if suffix != _SUFFIX[protocol]:
                raise ValueError("接口路径与所选 AI 协议不符")
            path = path[:-len(suffix)]
            if path.endswith(tuple(_SUFFIX.values())):
                raise ValueError(message)
            break
    return "https://" + host + path


def validate(provider, model, base_url=""):
    _, protocol, root, _ = service(provider)
    if not isinstance(model, str) or not model.isprintable() or len(model) > 256:
        raise ValueError("模型 ID 应为单行文本，最多 256 个字符")
    model = model.strip() or default_model(provider)
    if not model:
        raise ValueError("请填写准确的模型 ID")
    if root and base_url != "":
        raise ValueError("预置服务商不允许指定其他地址")
    return model, "" if root else _root(protocol, base_url)


class _Key(str):
    """Keep the legacy (provider, key, model) API while binding the destination."""
    def __repr__(self):
        return "<AI credential>"


def bind_key(provider, key, base_url=""):
    _, protocol, root, _ = service(provider)
    if root and base_url != "":
        raise ValueError("预置服务商不允许指定其他地址")
    bound = _Key(key)
    bound.provider = provider
    bound.base_url = "" if root else _root(protocol, base_url)
    return bound


def endpoint(provider, key):
    _, protocol, root, _ = service(provider)
    if provider != getattr(key, "provider", provider):
        raise ValueError("AI 密钥和服务商不匹配，请重新配置")
    return (root or _root(protocol, getattr(key, "base_url", ""))) + _SUFFIX[protocol]


def probe(provider, key, model, scope):
    from .ai_transport import generate
    started = time.monotonic()
    _, error = generate(provider, key, "Reply with just OK.", model, timeout=25, probe_scope=scope)
    if error:
        raise ValueError(error)
    return dict(ok=True, provider=provider, model=model, scope=scope,
                elapsed_ms=round((time.monotonic() - started) * 1000))
