"""T47 offline rehearsal only. The caller supplies a frozen workbench read
snapshot and a different, dedicated SQLite journal. No HTTP write permission.
The reviewed thread is authoritative, even after a candidate is checked.
"""
from dataclasses import asdict
import json
import re
import sqlite3

from . import evidence_links, evidence_store, forum_intake, review_evidence, review_thread
from .forum import TALK_ORIGIN
from .storage import ReviewConflict, checksum


_APP = 0x53504331
_KINDS = {"original_grant", "effective_change", "prior_requirement", "current_submission"}


def _check(db, *, empty=False):
    tables = {n for n, in db.execute("SELECT name FROM main.sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
    app = db.execute("PRAGMA main.application_id").fetchone()[0]
    version = db.execute("PRAGMA main.user_version").fetchone()[0]
    if empty and not tables and not app and not version:
        return False
    if app != _APP or version != 1 or tables != {"clause_events"}:
        raise ValueError("请使用独立的评审依据演练库")
    return True


def init(db):
    with evidence_store._atomic(db):
        if _check(db, empty=True):
            return
        db.execute(f"PRAGMA main.application_id={_APP}")
        db.execute("PRAGMA main.user_version=1")
        db.execute("""CREATE TABLE main.clause_events(
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, clause TEXT NOT NULL,
            previous TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(scope,clause,previous))""")


def _context(conn, raw, member):
    # _basis resolves primary to an issued subject. Never accept client-supplied
    # round, grant, source author, role or verification status.
    thread = review_thread.query(conn, raw, member)
    evidence = thread.get("evidence")
    if not evidence or not evidence["round_number"] or not evidence["target_floor"]:
        raise ValueError("未定位到评审事项")
    scope = {k: evidence[k] for k in ("topic_id", "grant_round", "week", "round_number",
                                       "resolved_subject", "target_floor")}
    target = next((r for r in evidence["items"] if r["kind"] == "current_submission"
                   and r["topic_id"] == scope["topic_id"] and r["floor"] == scope["target_floor"]), None)
    archive = review_evidence._archive(conn, scope["topic_id"])
    return thread, scope, target and target["revision"], archive.get("posts", {})


def _seed(evidence, kind, ref):
    # A disputed grant can locate the original announcement only. It is
    # never accepted as the subsequent change or as proof of an amount.
    return next((r["relationship_id"] for r in evidence["items"]
                 if r["kind"] == kind and (r["status"] == "已核实" or
                                           kind == "original_grant" and r["status"] == "部分核实")
                 and r["topic_id"] == ref["topic"] and r["floor"] == ref["floor"]
                 and str(r["post_id"]) == ref["post_id"] and r["revision"] == ref["revision"]), "")


def _view(db, thread, scope, material, posts):
    _check(db)
    scope_id = checksum(scope)
    history, heads = [], {}
    evidence = thread["evidence"]
    for event_id, clause, previous, body in db.execute(
            "SELECT id,clause,previous,body FROM main.clause_events WHERE scope=? ORDER BY rowid", (scope_id,)):
        row = json.loads(body)
        if (checksum(row) != event_id or row["scope"] != scope or row["clause"] != clause
                or row["previous"] != previous or previous != heads.get(clause, {}).get("id", "")):
            raise ValueError("依据记录或前序关系异常")
        ref = row["source"]
        post = posts.get(str(ref["floor"]), {})
        state = "待核实"
        if post.get("restricted", True) or not material or not post.get("username"):
            state = "资料缺失"
        elif (material != row["material"] or post["revision"] != ref["revision"]
              or str(post["post_id"]) != ref["post_id"] or checksum(post["username"]) != row["author"]
              or row["seed"] and row["seed"] != _seed(evidence, row["kind"], ref)):
            state = "存在冲突"
        # Even a formerly visible reason could quote a now restricted source.
        if state != "待核实":
            row["reason"] = ""
        row.update(id=event_id, status=state,
                   link=f"{TALK_ORIGIN}/t/{ref['topic']}/{ref['floor']}")
        heads[clause] = row
        history.append(row)
    return dict(evidence, candidates=list(heads.values()), clause_history=history,
                clause_version=checksum([thread["snapshot"], [r["id"] for r in history]]))


def query(db, conn, raw, member):
    """Same query string and identity as review_thread.query. Only return the
    evidence section, augmented with candidates. Never fill official gaps."""
    return _view(db, *_context(conn, raw, member))


def append(db, conn, raw, member, *, action, clause, kind, floor, revision, reason,
           at, version, previous=""):
    """Append one rehearsal event. 'check' records a review, never an approval.
    'supersede' requires an independently verified subsequent public change.
    """
    if (action not in ("register", "correct", "check", "supersede") or kind not in _KINDS
            or not isinstance(clause, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", clause)
            or type(floor) is not int or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500):
        raise ValueError("请核对登记类型、条款、楼层和理由")
    stamp = forum_intake._time(at)
    thread, scope, material, posts = _context(conn, raw, member)
    post = posts.get(str(floor), {})
    if (not material or post.get("restricted", True) or not post.get("username")
            or post["revision"] != revision or stamp < forum_intake._time(post["updated_at"])):
        raise ReviewConflict("提交或原楼版本不可核对")
    ref = evidence_links.Reference(scope["topic_id"], floor, str(post["post_id"]), revision)
    target = evidence_links.Target(scope["topic_id"], scope["grant_round"], scope["week"],
                                   str(scope["round_number"]), scope["resolved_subject"], clause, material)
    relation = evidence_links.key(target, ref, "requirement")
    with evidence_store._atomic(db):
        view = _view(db, thread, scope, material, posts)
        prior = next((r for r in view["candidates"] if r["clause"] == clause), None)
        if (version != view["clause_version"] or (prior is None) != (action == "register")
                or previous != (prior["id"] if prior else "")):
            raise ReviewConflict("依据或前序记录已变化，请重新核对")
        seed = _seed(view, kind, asdict(ref))
        # Hexadecimal IDs belong to independently located clause spans. Do
        # not let a registration transplant a known span into another matter.
        if not prior and review_thread.HASH.fullmatch(clause) and not any(
                c["clause_id"] == clause and c["floor"] == floor and c["revision"] == revision
                and c["kind"] == kind and c["relationship_id"] == seed
                for c in view.get("clause_candidates", ())):
            raise ReviewConflict("原文条款与本事项不符")
        if prior:
            if material != prior["material"] or stamp < forum_intake._time(prior["at"]):
                raise ReviewConflict("提交版本或操作时间不符")
            unchanged = relation == prior["relationship_id"] and kind == prior["kind"]
            if (action == "check") != unchanged:
                raise ReviewConflict("复核须指向原记录，更正须有变化")
            if action == "supersede" and not (
                    kind == "effective_change" and seed and prior["seed"] and prior["status"] == "待核实"
                    and prior["kind"] != "current_submission" and floor > prior["source"]["floor"]
                    and forum_intake._time(post["created_at"]) > forum_intake._time(prior["source_at"])):
                raise ReviewConflict("替代须有同一事项下已核实的后续生效决定")
        event = dict(scope=scope, material=material, clause=clause, source=asdict(ref),
                     source_at=post["created_at"], author=checksum(post["username"]), kind=kind,
                     relationship_id=relation, seed=seed, action=action, previous=previous,
                     actor=member, at=stamp.isoformat(), reason=reason.strip())
        identity = checksum(event)
        try:
            db.execute("INSERT INTO main.clause_events VALUES (?,?,?,?,?)",
                       (identity, checksum(scope), clause, previous, json.dumps(event, ensure_ascii=False)))
        except sqlite3.IntegrityError as error:
            raise ReviewConflict("依据登记重复或前序记录已变化") from error
        return identity
