"""Evidence relationships in an isolated projection, never a source of business decisions.

Only the caller's reviewed project/round registry can join topics. An evidence
revision is neither a ballot digest nor a current-thread access entitlement.
"""
from dataclasses import asdict, dataclass
from datetime import date, datetime
import json
import re

from . import evidence_store
from .storage import checksum


@dataclass(frozen=True)
class Target:
    project: str
    grant_round: str
    week: str = ""
    review_round: str = ""
    subject: str = ""
    requirement: str = ""
    material: str = ""
    opinion: str = ""  # opaque record key, not account or comment text


@dataclass(frozen=True)
class Reference:
    topic: str
    floor: int
    post_id: str
    revision: str


def _validate(target, ref, role):
    if role not in {"source", "commitment", "requirement", "delivery", "available", "citation", "payment"}:
        raise ValueError("unsupported evidence relation")
    if not target.project or not target.grant_round or not all(
            isinstance(v, str) and (not v or re.fullmatch(r"[a-zA-Z0-9_./:-]{1,192}", v))
            for v in asdict(target).values()):
        raise ValueError("use stable internal identifiers")
    if type(ref.floor) is not int or ref.floor < 1 or not re.fullmatch(r"[a-f0-9]{64}", ref.revision):
        raise ValueError("an exact floor and revision are required")
    if target.week and date.fromisoformat(target.week).isoformat() != target.week:
        raise ValueError("invalid review period")
    if target.review_round and (not target.week or not re.fullmatch("[1-9][0-9]*", target.review_round)):
        raise ValueError("round without period")
    if target.subject and not target.week:
        raise ValueError("subject without period")
    if target.opinion and not (target.week and target.subject):
        raise ValueError("opinion requires an explicit subject")
    if role == "source" and any((target.week, target.subject, target.requirement, target.material, target.opinion)):
        raise ValueError("source membership does not establish a business basis")
    if role in {"citation", "available"} and not target.opinion:
        raise ValueError("an opinion key is required")
    if role == "requirement" and not target.requirement:
        raise ValueError("a requirement key is required")
    if role == "delivery" and not (target.material and target.subject):
        raise ValueError("delivery requires material and subject")


def key(target, ref, role):
    _validate(target, ref, role)
    origin = evidence_store.source_key("talk", ref.topic, ref.post_id)
    return checksum(["spark.link.v1", role, asdict(target), origin, ref.floor, ref.revision])


class Index:
    """Read-only inputs. approved contains independently pinned exact relationship IDs.

    Even an exact match for a material, address or period is not an approval.
    A single source may have separate edges to several subjects and periods.
    """
    def __init__(self, current, history, registry, approved=()):
        self.current = {}
        for (topic, floor, revision), post in current.items():
            if (topic, floor) in self.current or post["revision"] != revision:
                raise ValueError("ambiguous current revision")
            self.current[topic, floor] = post
        self.history = history
        self.registry = registry
        self.approved = frozenset(approved)

    def assess(self, target, ref, role, *, supersedes=""):
        identity = key(target, ref, role)
        if supersedes and (supersedes == identity or not re.fullmatch("[a-f0-9]{64}", supersedes)):
            raise ValueError("invalid predecessor")
        def result(status, reason, *, historical=False):
            return dict(id=identity, target=asdict(target), role=role, source=asdict(ref),
                        status=status, reason=reason, historical=historical, supersedes=supersedes)
        scope = self.registry.get(ref.topic)
        if not scope:
            return result("待核实", "项目或资助轮缺少独立映射")
        if scope != (target.project, target.grant_round):
            return result("存在冲突", "来源主题与项目或资助轮不符")
        current = self.current.get((ref.topic, ref.floor))
        if not current or current["restricted"]:
            return result("资料缺失", "当前楼层不可访问")
        if str(current["post_id"]) != ref.post_id:
            return result("存在冲突", "楼层和原帖编号不一致")
        old = current["revision"] != ref.revision
        post = self.history.get((ref.topic, ref.floor, ref.revision)) if old else current
        if not post or post["restricted"]:
            return result("资料缺失", "未取得精确版本，禁止改绑最新版")
        if post["revision"] != ref.revision or str(post["post_id"]) != ref.post_id:
            return result("存在冲突", "历史版本与原帖不符")
        if role != "source" and identity not in self.approved:
            return result("待核实", "仅候选，缺少对应事项和版本的独立依据", historical=old)
        if old:
            return result("部分核实", "原依据保留，当前材料已变化", historical=True)
        if role == "available":
            return result("部分核实", "仅能证明当时可用，不能证明阅读或引用")
        return result("已核实", "来源归属及版本相符，未判断业务结果")


def save(db, rows, observed_at, *, index):
    """Append immutable observations to a separate link database. Never rewrite an earlier association."""
    if not datetime.fromisoformat(observed_at).tzinfo:
        raise ValueError("observation requires timezone")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name!='evidence_links'").fetchone():
        raise ValueError("use a separate evidence link store")
    db.execute("CREATE TABLE IF NOT EXISTS evidence_links (id TEXT, stamp TEXT, body TEXT NOT NULL,"
               "PRIMARY KEY(id,stamp))")
    db.execute("SAVEPOINT evidence_links_batch")
    try:
        for row in rows:
            if set(row) != {"id", "target", "role", "source", "status", "reason", "historical", "supersedes"}:
                raise ValueError("unexpected evidence fields")
            uid = key(Target(**row["target"]), Reference(**row["source"]), row["role"])
            if uid != row["id"]:
                raise ValueError("relationship identity changed")
            proof = index.assess(Target(**row["target"]), Reference(**row["source"]), row["role"],
                                 supersedes=row["supersedes"])
            if row != proof:
                raise ValueError("unverified attribution or unexpected payload")
            body = json.dumps(proof, sort_keys=True, ensure_ascii=False)
            prior = db.execute("SELECT body FROM evidence_links WHERE id=? AND stamp=?", (uid, observed_at)).fetchone()
            if prior and prior[0] != body:
                raise ValueError("same observation has conflicting evidence")
            if row["supersedes"]:
                replaced = db.execute("SELECT body FROM evidence_links WHERE id=?", (row["supersedes"],)).fetchone()
                if not replaced or any(json.loads(replaced[0])[k] != row[k] for k in ("target", "role")):
                    raise ValueError("cannot supersede another subject")
            db.execute("INSERT OR IGNORE INTO evidence_links VALUES(?,?,?)", (uid, observed_at, body))
    except BaseException:
        db.execute("ROLLBACK TO evidence_links_batch")
        raise
    finally:
        db.execute("RELEASE evidence_links_batch")
