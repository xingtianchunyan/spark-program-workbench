"""Detached, redacted source projection for a parallel migration rehearsal.

Callers supply a separate SQLite connection, complete observations and a clock.
No raw archive, network fetch, production database or business write is needed.
"""
from contextlib import contextmanager
import json
import re

from . import forum_intake as intake
from .forum import TALK_ORIGIN
from .storage import checksum

_APP = 0x53505631
_TABLES = {"talk_source", "talk_revision", "talk_observation"}


def _require(ok, message):
    if not ok:
        raise intake.IntakeError(message)


def source_key(kind, *parts):
    """Stable object identity, independent of its revision, position or display label."""
    _require(isinstance(kind, str) and len(parts) == {
        "talk": 2, "chain": 4, "attachment": 2, "legacy": 3
    }.get(kind) and all(isinstance(x, str) and 0 < len(x) <= 1024 and x == x.strip()
                        and x.isprintable() for x in parts), "来源类型、字段或范围无效")
    if kind == "talk":
        _require(all(str(intake._number(x)) == x for x in parts), "论坛来源编号必须规范")
        parts = (TALK_ORIGIN, *parts)
    elif kind == "chain":
        network, tx, index, asset = parts
        _require(asset in {"ckb": ("CKB", "USDI"), "eth": ("USDT",)}.get(network, ())
                 and re.fullmatch(r"0x[0-9a-f]{64}", tx) and int(tx, 16)
                 and re.fullmatch(r"0|[1-9][0-9]{0,9}", index) and int(index) < 2**32,
                 "链上来源必须指定网络、完整交易、输出或日志位置与资产")
    return checksum(["spark.source.v1", kind, *parts])


@contextmanager
def _atomic(conn):
    # Unlike executescript or a connection context, also preserve a caller's
    # pending transaction, including when replay is run in autocommit mode.
    conn.execute("SAVEPOINT evidence_projection")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO evidence_projection")
        raise
    finally:
        conn.execute("RELEASE evidence_projection")


def _check(conn, *, allow_empty=False):
    objects = {name for name, in conn.execute(
        "SELECT name FROM main.sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
    app = conn.execute("PRAGMA main.application_id").fetchone()[0]
    version = conn.execute("PRAGMA main.user_version").fetchone()[0]
    if allow_empty and not objects and app == version == 0:
        return False
    _require(app == _APP and version == 1 and objects == _TABLES,
             "请使用独立资料库，不能写入工作台业务库或其他版本")
    return True


def init(conn):
    """Create the projection only in an empty database. Never migrate a service DB."""
    with _atomic(conn):
        if _check(conn, allow_empty=True):
            return
        conn.execute(f"PRAGMA main.application_id={_APP}")
        conn.execute("PRAGMA main.user_version=1")
        conn.execute("""CREATE TABLE main.talk_source(
            source TEXT PRIMARY KEY, topic TEXT NOT NULL, floor INTEGER NOT NULL,
            post_id INTEGER NOT NULL UNIQUE, author_id INTEGER, current TEXT NOT NULL,
            restricted INTEGER NOT NULL, UNIQUE(topic, floor))""")
        conn.execute("""CREATE TABLE main.talk_revision(
            source TEXT NOT NULL, revision TEXT NOT NULL, first_seen TEXT NOT NULL,
            version INTEGER, payload TEXT, PRIMARY KEY(source, revision))""")
        conn.execute("""CREATE TABLE main.talk_observation(
            topic TEXT NOT NULL, stamp TEXT NOT NULL, manifest TEXT NOT NULL,
            PRIMARY KEY(topic, stamp))""")


def _snapshot(topic, stamp):
    _require(isinstance(topic, dict) and not topic.get("issues") and topic.get("visible") is not False
             and not topic.get("deleted_at") and topic.get("archetype") != "private_message",
             "只接收完整公开主题")
    key = str(intake._number(topic.get("id")))
    at = intake._time(stamp)
    rows = intake._collect({}, topic, key, at)
    stream = topic["post_stream"]
    posts = stream["posts"]
    highest = max(map(int, rows))
    _require(isinstance(stream.get("stream"), list)
             and [intake._number(v) for v in stream["stream"]] == [r["post_id"] for r in rows.values()]
             and intake._number(topic.get("highest_post_number")) == highest
             and intake._number(topic.get("posts_count")) in
                 {len(rows), sum(p.get("post_type") != 3 for p in posts)},
             "缺少完整公开索引或顺序、数量不符")
    metadata = {}
    for p in posts:
        _require(str(p.get("topic_id")) == key, "缺少稳定的楼层所属主题")
        n = int(p["post_number"])
        author, version = p.get("user_id"), p.get("version")
        # Some public, regular posts have Discourse's negative system ID.
        # Preserve the post and its version, never assign a member identity.
        if type(author) is int and author < 0:
            author = None
        if rows[str(n)]["restricted"]:
            author = version = None
        metadata[n] = (intake._number(author) if author is not None else None,
                       intake._number(version) if version is not None else None)
    return key, at, rows, metadata


def _decode(raw, post_id, revision, restricted):
    _require(raw, "资料版本未保存或已封锁")
    item = json.loads(raw)
    _require(item.get("post_id") == post_id and item.get("restricted") is bool(restricted)
             and revision == item.get("revision")
             and checksum({k: v for k, v in item.items() if k != "revision"}) == revision,
             "资料摘要与来源不一致")
    return item


def capture(conn, topic, stamp):
    """Append one complete observation. No overwrite on stale or ambiguous input."""
    _append(conn, *_snapshot(topic, stamp))


def _append(conn, key, at, rows, metadata):
    """Only for an already validated _snapshot, inside this package."""
    manifest = checksum([[n, data["revision"], *metadata[int(n)]] for n, data in rows.items()])
    with _atomic(conn):
        _check(conn)
        prior = conn.execute("""SELECT stamp, manifest FROM main.talk_observation
            WHERE topic=? ORDER BY stamp DESC LIMIT 1""", (key,)).fetchone()
        if prior:
            last = intake._time(prior[0])
            _require(at > last or (at == last and manifest == prior[1]), "已有更新或同期不同的观察")
            if at == last:
                return
        old = {n: (pid, author, revision, restricted, version, raw)
               for n, pid, author, revision, restricted, version, raw in conn.execute("""
               SELECT s.floor,s.post_id,s.author_id,s.current,s.restricted,v.version,v.payload
               FROM main.talk_source s LEFT JOIN main.talk_revision v
               ON v.source=s.source AND v.revision=s.current WHERE s.topic=?""", (key,))}
        _require(old.keys() <= metadata.keys(), "本次缺少已观察楼层")
        for n, (author, version) in metadata.items():
            item = rows[str(n)]
            pid, revision = item["post_id"], item["revision"]
            source = source_key("talk", key, str(pid))
            if n in old:
                old_id, user, prev, restricted, before_version, raw = old[n]
                before = _decode(raw, old_id, prev, restricted)
                _require(old_id == pid, "既有楼层不可改绑帖子")
                if not item["restricted"]:
                    _require(not restricted and (user is None or user == author)
                             and before["created_at"] == item["created_at"], "帖子重新可见或作者、时间已变")
                    _require(before_version is None or (version is not None and version >= before_version),
                             "修订号缺失或倒退")
                    if revision != prev:
                        _require((before_version is None or version > before_version)
                                 and intake._time(item["updated_at"]) > intake._time(before["updated_at"]),
                                 "同版内容冲突或修订时间倒退")
                if revision == prev:
                    _require(version == before_version and user == author, "同一版本的来源信息不一致")
                    continue
                if item["restricted"]:
                    # Keep only the old version locators, never a reusable copy of the old text.
                    conn.execute("UPDATE main.talk_revision SET payload=NULL WHERE source=?", (source,))
                conn.execute("""UPDATE main.talk_source SET current=?,restricted=?,author_id=?
                    WHERE source=?""", (revision, item["restricted"], author, source))
            else:
                _require(not conn.execute("SELECT 1 FROM main.talk_source WHERE post_id=?", (pid,)).fetchone(),
                         "帖子编号不可跨主题或楼层重复绑定")
                conn.execute("INSERT INTO main.talk_source VALUES (?,?,?,?,?,?,?)",
                             (source, key, n, pid, author, revision, item["restricted"]))
            conn.execute("INSERT INTO main.talk_revision VALUES (?,?,?,?,?)",
                         (source, revision, at.isoformat(), version, json.dumps(item, ensure_ascii=False)))
        conn.execute("INSERT INTO main.talk_observation VALUES (?,?,?)", (key, at.isoformat(), manifest))


def records(conn, history=False):
    """Visible stored revisions, or only current markers for restricted posts."""
    with _atomic(conn):
        _check(conn)
        result = {}
        for source, topic, n, pid, restricted, rev, raw in conn.execute("""
                SELECT s.source,s.topic,s.floor,s.post_id,s.restricted,v.revision,v.payload
                FROM main.talk_source s LEFT JOIN main.talk_revision v ON s.source=v.source
                 AND (s.current=v.revision OR (? AND s.restricted=0))
                ORDER BY s.topic,s.floor,v.first_seen""", (int(history),)):
            _require(source == source_key("talk", topic, str(pid)), "帖子来源不一致")
            result[topic, n, rev] = _decode(raw, pid, rev, restricted)
        return result
