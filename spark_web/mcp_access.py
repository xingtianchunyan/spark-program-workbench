"""Committee delegations. Only the HTTPS wallet UI can grant or commit a proposal."""
import hashlib
import json
import os
import secrets
import time
from urllib.parse import urlencode

from . import meeting_agenda

MEMBERS = meeting_agenda.VOTING_MEMBERS | {"xingtianchunyan"}
READ, PREPARE = "committee.read", "committee.prepare"
SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_clients(id TEXT PRIMARY KEY, metadata TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS ai_requests(id TEXT PRIMARY KEY, request TEXT, expires INTEGER);
CREATE TABLE IF NOT EXISTS ai_grants(
 id TEXT PRIMARY KEY, owner TEXT, member TEXT, address_hash TEXT, label TEXT,
 client TEXT, prepare INTEGER, expires INTEGER, revoked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS ai_tokens(
 digest TEXT PRIMARY KEY, grant_id TEXT, kind TEXT, expires INTEGER, extra TEXT);
CREATE INDEX IF NOT EXISTS ai_grant_idx ON ai_tokens(grant_id);
CREATE TABLE IF NOT EXISTS ai_proposals(
 id TEXT PRIMARY KEY, grant_id TEXT, proposal TEXT, created INTEGER, expires INTEGER);
"""


def enabled():
    return os.environ.get("SPARK_MCP_ENABLED") == "1" and os.environ.get("SPARK_TEAM_MODE") == "1"


def now():
    return int(time.time())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def secret():
    return secrets.token_urlsafe(32)


def identity(user):
    return (user or "").strip().removeprefix("@").casefold()


def event(conn, actor, action, target, details=None):
    from .storage import utcnow
    conn.execute("INSERT INTO audit_events(actor,action,target,details_json,created_at) VALUES(?,?,?,?,?)",
                 (actor, "mcp_" + action, target, json.dumps(details or {}), utcnow()))


def token(conn, gid, kind, seconds, extra=None):
    value = secret()
    conn.execute("INSERT INTO ai_tokens VALUES(?,?,?,?,?)",
                 (digest(value), gid, kind, now() + seconds, json.dumps(extra or {})))
    return value


def active(conn, gid, bindings):
    row = conn.execute("""SELECT g.*,u.forum_username FROM ai_grants g JOIN users u ON g.owner=u.username
        WHERE g.id=? AND u.enabled=1 AND NOT g.revoked AND g.expires>?""", (gid, now())).fetchone()
    if row and identity(row["forum_username"]) == row["member"] in MEMBERS and any(
            member == row["member"] and digest(addr) == row["address_hash"] for addr, member in bindings.items()):
        return dict(row)
    raise PermissionError("授权失效，请重新连接")


def lookup(conn, raw, kind, bindings):
    row = conn.execute("SELECT * FROM ai_tokens WHERE digest=? AND kind=? AND expires>?",
                       (digest(raw), kind, now())).fetchone()
    if row:
        grant = active(conn, row["grant_id"], bindings)
        return grant, min(row["expires"], grant["expires"]), json.loads(row["extra"])
    raise PermissionError("凭证无效")


def revoke(conn, gid):
    conn.execute("UPDATE ai_grants SET revoked=1 WHERE id=?", (gid,))
    for table in ("ai_tokens", "ai_proposals"):
        conn.execute(f"DELETE FROM {table} WHERE grant_id=?", (gid,))


def cleanup(conn):
    for table in ("ai_tokens", "ai_requests", "ai_proposals", "ai_grants"):
        conn.execute(f"DELETE FROM {table} WHERE expires<=?", (now(),))


def manage(store, session, address, bindings, data):
    from . import mcp_tools
    owner, member = session["username"], identity(session.get("forum_username"))
    if session.get("auth_method") != "wallet" or member not in MEMBERS or bindings.get(address) != member:
        raise PermissionError("仅限绑定钱包的委员会账号")
    action, key = data.get("action"), str(data.get("id") or "")
    if action == "confirm":
        return mcp_tools.confirm(store, owner, key, bindings)
    with store.transaction() as conn:
        cleanup(conn)
        if action == "list":
            grants = [dict(r) for r in conn.execute(
                "SELECT id,label,prepare,expires FROM ai_grants WHERE owner=? AND NOT revoked", (owner,))]
            pending = []
            for r in conn.execute("""SELECT p.*,g.label FROM ai_proposals p JOIN ai_grants g ON g.id=p.grant_id
                    WHERE g.owner=? AND NOT g.revoked ORDER BY p.created DESC""", (owner,)):
                pending.append(dict(id=r["id"], label=r["label"], expires=r["expires"],
                                    **json.loads(r["proposal"])["display"]))
            return {"grants": grants, "pending": pending}
        if action == "dismiss":
            conn.execute("DELETE FROM ai_proposals WHERE id=? AND grant_id IN (SELECT id FROM ai_grants WHERE owner=?)",
                         (key, owner))
            event(conn, owner, action, key[:48])
            return {}
        if action == "revoke":
            if not conn.execute("SELECT 1 FROM ai_grants WHERE owner=? AND id=?", (owner, key)).fetchone():
                raise PermissionError("无此授权")
            revoke(conn, key)
            event(conn, owner, action, key)
            return {}
        if action not in ("consent", "inspect", "deny", "create"):
            raise ValueError("无效操作")
        client = "personal"
        prepare = data.get("prepare") is True
        label = str(data.get("label") or "个人客户端").strip()[:60]
        if action != "create":
            row = conn.execute("SELECT request FROM ai_requests WHERE id=?", (key,)).fetchone()
            if not row:
                raise ValueError("连接请求已过期，请从 AI 客户端重试")
            req = json.loads(row[0])
            client, label = req["client_id"], req["name"]
            requested_prepare = PREPARE in req["scopes"]
            redirect = req["redirect_uri"]
            if action == "inspect":
                return {"label": label, "redirect": redirect, "prepare": requested_prepare}
            conn.execute("DELETE FROM ai_requests WHERE id=?", (key,))
            params = {"iss": os.environ["SPARK_TEAM_HTTPS_ORIGIN"].rstrip("/") + "/"}
            if req.get("state") is not None:
                params["state"] = req["state"]
            if action == "deny":
                event(conn, owner, action, client)
                return {"redirect": redirect + "?" + urlencode(dict(params, error="access_denied"))}
            # Both the client request and the wallet consent must allow suggestions.
            # Bind that same ceiling to the code and every future token refresh.
            prepare = requested_prepare and prepare
            req["scopes"] = [READ, PREPARE] if prepare else [READ]
        gid = secret()
        seconds = 30 * 86400
        conn.execute("INSERT INTO ai_grants VALUES(?,?,?,?,?,?,?,?,0)",
                     (gid, owner, member, digest(address), label, client, prepare, now()+seconds))
        active(conn, gid, bindings)
        event(conn, owner, action, gid, {"prepare": prepare, "client": client})
        if action == "create":
            return {"token": token(conn, gid, "access", seconds)}
        params["code"] = token(conn, gid, "code", 90, req)
        return {"redirect": redirect + "?" + urlencode(params)}
