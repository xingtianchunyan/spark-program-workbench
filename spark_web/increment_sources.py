"""Detached T43 pipeline. Inputs are observations, never network or account handles.

Only the material store receives sanitized posts. Each completed journal entry
commits the derived manifest, never the authority to update a vote or payee.
"""
from dataclasses import replace
import sqlite3

from . import evidence_increment as inc, evidence_links, evidence_store, forum_intake, payment_guard
from .storage import checksum

TALK_SCOPE = ("timeline", "stage", "tasks", "decisions", "closure")


def _previous(state, sequence):
    prior = state.batch
    return prior.previous if prior and prior.sequence == sequence else state.cursor


def _batch(journal, source, target, sequence, at, upper, version, *, failure=None):
    at = inc._time(at)
    state = journal.read(source, target)
    previous = _previous(state, sequence)
    value = inc.Observation(source, target, sequence, previous, upper, at, version, failure)
    if state.batch and state.batch.at == at and state.batch.version != version and not state.batch.failure:
        raise ValueError("conflicting content at a completed observation time")
    return value


def derive(journal, batch, build, *, affected=None, clock=None):
    """Resume a verified calculation or retry a failed one. A failed item is never current."""
    state = journal.observe(batch)
    if batch.failure or state.status()["business"] == "current":
        return state
    areas = affected or (batch.source,)
    now = clock or (lambda: state.attempted_at)
    # Build in memory before acknowledging verification. No intermediate
    # record is visible to consumers if the process stops here.
    try:
        result = build()
    except (ValueError, TypeError, OverflowError, KeyError, LookupError, sqlite3.Error, OSError):
        failure = inc.Failure("verify", areas, batch.target)
        if state.verified_version == batch.version:
            return journal.apply(batch, now(), None, failure=inc.Failure("apply", areas, batch.target))
        return journal.verify(batch, now(), failure=failure)
    journal.verify(batch, now())
    try:
        return journal.apply(batch, now(), result)
    except (sqlite3.Error, OSError, ValueError):
        # If the journal itself is unavailable propagate its error. The last
        # committed state remains resumable, never manufacture a receipt.
        return journal.apply(batch, now(), None, failure=inc.Failure("apply", areas, batch.target))


def project(journal, area, key, sequence, at, dependency, build, **kw):
    """Check a materialized business result, independently of forum freshness."""
    version = checksum(["spark.increment.v1", area, key, dependency])
    batch = _batch(journal, area, key, sequence, at, version, version)
    return derive(journal, batch, build, **kw)


def _relations(db, key):
    records = {}
    for floor, pid, rev, restricted, raw in db.execute("""
            SELECT s.floor,s.post_id,s.current,s.restricted,v.payload FROM talk_source s
            JOIN talk_revision v ON s.source=v.source AND s.current=v.revision WHERE s.topic=?""", (key,)):
        records[key, floor, rev] = evidence_store._decode(raw, pid, rev, restricted)
    group = payment_guard.round_id(key)
    index = evidence_links.Index(records, records, {key: (group, group)})
    result = {}
    for (_, floor, rev), row in records.items():
        ref = evidence_links.Reference(key, floor, str(row["post_id"]), rev)
        edge = index.assess(evidence_links.Target(group, group), ref, "source")
        expected = "资料缺失" if row["restricted"] else "已核实"
        if edge["status"] != expected:
            raise ValueError("unverified source binding")
        result[evidence_store.source_key("talk", key, ref.post_id)] = checksum([floor, rev, edge["id"]])
    return result


def talk(journal, db, key, raw, sequence, at, *, clock=None):
    """Check the full index before advancing. The source DB is independent of the workbench."""
    if str(forum_intake._number(key)) != key:
        raise ValueError("non-canonical topic")
    at = inc._time(at)
    prior = journal.read("talk", key)
    previous = _previous(prior, sequence)
    resume = "index"
    try:
        if str(raw.get("id")) != key:
            raise ValueError("topic mismatch")
        stream = raw["post_stream"]
        index = stream["stream"]
        present = {r["id"] for r in stream["posts"]}
        for pid in index:
            if type(pid) is int and pid > 0 and pid not in present:
                resume = str(pid)
                raise ValueError("incomplete stream")
        # Canonical revisions include edited links and visibility, even if
        # the ID index and the highest floor have not changed.
        _, stamp, rows, metadata = evidence_store._snapshot(raw, at)
        versions = {r["post_id"]: "restricted" if r["restricted"] else r["revision"] for r in rows.values()}
        batch = inc.talk(key, sequence, previous, at, index, versions)
        batch = replace(batch, version=checksum([batch.version, sorted(metadata.items())]))
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
        failure = inc.Failure("collect", TALK_SCOPE, resume)
        return journal.observe(_batch(journal, "talk", key, sequence, at, previous or "start", None, failure=failure))

    # Reject a late input before touching the source DB. A completed source
    # save followed by a crash can safely be replayed with its original stamp.
    if prior.batch and prior.batch.at == at and not prior.batch.failure and prior.batch.version != batch.version:
        raise ValueError("conflicting source at one timestamp")
    if db.in_transaction:
        raise ValueError("material store requires an independent commit")
    old = {r[0] for r in db.execute("SELECT post_id FROM talk_source WHERE topic=?", (key,))}
    if old - present:
        failure = inc.Failure("collect", TALK_SCOPE, str(min(old - present)))
        return journal.observe(replace(batch, version=None, failure=failure))
    prior.observe(batch)
    try:
        evidence_store._append(db, key, stamp, rows, metadata)
    except (ValueError, sqlite3.Error, OSError):
        if db.in_transaction:
            db.rollback()
        failure = inc.Failure("collect", TALK_SCOPE, "archive")
        return journal.observe(replace(batch, version=None, failure=failure))

    def verify():
        result = _relations(db, key)
        if len(result) != len(index):
            raise ValueError("incomplete material database")
        return result
    return derive(journal, batch, verify, affected=TALK_SCOPE, clock=clock)
