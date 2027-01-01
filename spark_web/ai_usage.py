"""Log provider usage counters without recording prompts or credentials."""

import json

from contextlib import contextmanager
from contextvars import ContextVar


_operation = ContextVar("spark_ai_operation", default="desktop")


@contextmanager
def operation(name):
    token = _operation.set(name)
    try:
        yield
    finally:
        _operation.reset(token)


def record(response, provider, model, prompt):
    usage = response.get("usage") or {}
    counters = {name: usage[name] for name in ("prompt_tokens", "completion_tokens", "total_tokens")
                if type(usage.get(name)) is int}
    for group, name, label in (("prompt_tokens_details", "cached_tokens", "cached_tokens"),
                               ("completion_tokens_details", "reasoning_tokens", "reasoning_tokens")):
        value = (usage.get(group) or {}).get(name)
        if type(value) is int:
            counters[label] = value
    print("spark_ai_usage " + json.dumps({
        "operation": _operation.get(), "provider": provider, "model": model,
        "prompt_chars": len(prompt), **counters,
    }), flush=True)


def current_operation():
    return _operation.get()


def failure(operation, provider, scope, kind, elapsed_ms):
    print("spark_ai_failure " + json.dumps({
        "operation": operation, "provider": provider, "scope": scope,
        "kind": kind, "elapsed_ms": elapsed_ms,
    }), flush=True)
