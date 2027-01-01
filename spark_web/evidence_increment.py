"""T40: pure transitions for one source and one object. No fetch, scheduler or business write.

A cursor is an opaque source checkpoint. A sequence orders observations, including
retries from the same cursor. The version covers the *whole* material at that
checkpoint, not only a page or an update timestamp.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import re

from .storage import checksum


def _time(value):
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("timestamp requires timezone")
    return stamp.astimezone(timezone.utc).isoformat()


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,180}", value):
        raise ValueError("invalid source identifier")
    return value


@dataclass(frozen=True)
class Failure:
    step: str
    affected: tuple[str, ...]
    resume: str

    def __post_init__(self):
        if (self.step not in ("collect", "verify", "apply") or type(self.affected) is not tuple
                or not self.affected):
            raise ValueError("failure requires stage and scope")
        for value in (*self.affected, self.resume):
            _id(value)


@dataclass(frozen=True)
class Observation:
    source: str
    target: str
    sequence: int
    previous: str | None
    upper: str
    at: str
    version: str | None
    failure: Failure | None = None


@dataclass(frozen=True)
class Progress:
    source: str
    target: str
    batch: Observation | None = None
    cursor: str | None = None
    complete_at: str | None = None
    verified_at: str | None = None
    updated_at: str | None = None
    verified_version: str | None = None
    updated_version: str | None = None
    failure: Failure | None = None
    attempted_at: str | None = None

    def observe(self, batch):
        if ((_id(batch.source), _id(batch.target)) != (self.source, self.target)
                or type(batch.sequence) is not int or batch.sequence < 1):
            raise ValueError("wrong source, target or sequence")
        if batch == self.batch:
            return self
        stamp = _time(batch.at)
        _id(batch.upper)
        if ((self.batch and batch.sequence <= self.batch.sequence) or batch.previous != self.cursor
                or self.attempted_at and stamp < self.attempted_at):
            raise ValueError("stale or conflicting observation")
        if batch.source == "chain" and (
                not re.fullmatch(r"(0|[1-9][0-9]{0,19})", batch.upper)
                or self.cursor is not None and int(batch.upper) < int(self.cursor)):
            raise ValueError("chain height requires an explicit recovery on rollback")
        if batch.failure is not None:
            if (not isinstance(batch.failure, Failure) or batch.failure.step != "collect"
                    or batch.version is not None):
                raise ValueError("partial observation cannot certify the whole material")
            return replace(self, batch=batch, attempted_at=stamp, failure=batch.failure)
        if not isinstance(batch.version, str) or not re.fullmatch("[0-9a-f]{64}", batch.version):
            raise ValueError("missing complete material version")
        # An obsolete recovery point must never be reused for new material.
        issue = (self.failure if self.batch and self.batch.version == batch.version else None)
        return replace(self, batch=batch, attempted_at=stamp, failure=issue, cursor=batch.upper,
                       complete_at=stamp)

    def result(self, batch, step, at, *, failure=None):
        """Acknowledge a specific completed check or confirmed business write, never initiate it."""
        if not batch or batch != self.batch or batch.failure or step not in ("verify", "apply"):
            raise ValueError("incomplete or superseded batch")
        if step == "apply" and (self.verified_version != batch.version
                                or self.failure and self.failure.step == "verify"):
            raise ValueError("unverified material")
        if failure is not None and (not isinstance(failure, Failure) or failure.step != step):
            raise ValueError("wrong recovery stage")
        version = self.verified_version if step == "verify" else self.updated_version
        # A timeout notification may arrive after an acknowledged success.
        # Never reopen a completed step or reapply an unchanged version.
        if version == batch.version:
            return self
        stamp = _time(at)
        if stamp < self.attempted_at:
            raise ValueError("late result")
        if failure is not None:
            return replace(self, failure=failure, attempted_at=stamp,
                           verified_version=None if step == "verify" else self.verified_version,
                           updated_version=None)
        if step == "verify":
            pending = self.failure if self.failure and self.failure.step == "apply" else None
            return replace(self, verified_at=stamp, verified_version=batch.version,
                           failure=pending, attempted_at=stamp)
        return replace(self, updated_at=stamp, updated_version=batch.version, failure=None, attempted_at=stamp)

    def status(self):
        def state(version, step):
            if version is None:
                previous = self.verified_at if step == "verify" else self.updated_at
                return "stale" if previous else "unknown"
            if (version != self.batch.version or self.failure and
                    (step == "apply" or self.failure.step != "apply")):
                return "stale"
            return "current"
        return dict(source=self.source, target=self.target, cursor=self.cursor,
                    collected_at=_time(self.batch.at) if self.batch else None,
                    complete_at=self.complete_at, verified_at=self.verified_at, updated_at=self.updated_at,
                    verification=state(self.verified_version, "verify"), business=state(self.updated_version, "apply"),
                    failure=vars(self.failure).copy() if self.failure else None)


def talk(topic, sequence, previous, at, index, revisions):
    """The current public stream, not a consecutive floor range, defines coverage.

    revisions maps a post ID to a digest or the explicit marker 'restricted'.
    An absent ID or unobserved revision is a gap, not evidence of restriction.
    """
    if (not isinstance(index, (list, tuple)) or not index or not isinstance(revisions, dict)
            or any(type(i) is not int or i <= 0 for i in (*index, *revisions))
            or len(set(index)) != len(index) or revisions.keys() - set(index)):
        raise ValueError("invalid or inconsistent Talk index")
    upper = checksum(index)
    for pid in index:
        revision = revisions.get(pid)
        if revision is None:
            return Observation("talk", topic, sequence, previous, upper, at, None,
                               Failure("collect", ("thread", "evidence"), str(pid)))
        if revision != "restricted" and not (isinstance(revision, str) and
                                              re.fullmatch("[0-9a-f]{64}", revision)):
            raise ValueError("invalid post version")
    return Observation("talk", topic, sequence, previous, upper, at,
                       checksum([[pid, revisions[pid]] for pid in index]))
