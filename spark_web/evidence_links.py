"""Evidence relationships in an isolated projection, never a source of business decisions.

Only the caller's reviewed project/round registry can join topics. An evidence
revision is neither a ballot digest nor a current-thread access entitlement.
"""
from dataclasses import asdict, dataclass
from datetime import date, datetime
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
