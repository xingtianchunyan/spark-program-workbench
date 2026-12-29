"""Shared exceptions and per-request write guard, independent of the REST client."""
import re
from contextlib import contextmanager
from contextvars import ContextVar


class NotionError(RuntimeError):
    pass


class NotionConflict(NotionError):
    pass


_refresh_policy = ContextVar("spark_refresh_notion_writes", default=None)


@contextmanager
def refresh_policy(allow_write):
    """A manual request on another thread must not inherit a scanner's policy."""
    token = _refresh_policy.set(allow_write)
    try:
        yield
    finally:
        _refresh_policy.reset(token)


def _check_access(method, path):
    allow = _refresh_policy.get()
    if allow is None or allow():
        return
    if method == "GET" or (method == "POST" and re.fullmatch(r"/data_sources/[^/]+/query", path)):
        return
    raise NotionError("自动写入已关闭，未发送 Notion 修改请求。请在同步页手动执行。")
