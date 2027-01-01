"""T43. Durable checkpoints for a separate rehearsal DB, never the application store.

One SQLite row holds both the checkpoint and the last successful result for a
single source/object. Derived records are identified and compared by digest.
"""
from contextlib import contextmanager
from dataclasses import asdict, replace
import json
import re

from . import evidence_increment as inc
from .storage import checksum


_APP = 0x53504A31
_DIGEST = re.compile("[0-9a-f]{64}")


@contextmanager
def _atomic(conn):
    # With a concurrent reader, releasing the outermost savepoint can fail
    # after the write. Roll back that uncommitted success before any retry.
    nested = conn.in_transaction
    conn.execute("SAVEPOINT increment_checkpoint")
    try:
        yield
        conn.execute("RELEASE increment_checkpoint")
    except BaseException:
        if conn.in_transaction:
            if nested:
                conn.execute("ROLLBACK TO increment_checkpoint")
                conn.execute("RELEASE increment_checkpoint")
            else:
                conn.execute("ROLLBACK")
        raise


def _check(conn, *, initialize=False):
    objects = list(conn.execute("SELECT type, name FROM main.sqlite_master WHERE name NOT GLOB 'sqlite_*'"))
    version = conn.execute("PRAGMA main.user_version").fetchone()[0]
    app = conn.execute("PRAGMA main.application_id").fetchone()[0]
    if initialize and not objects and not app and not version:
        conn.execute(f"PRAGMA main.application_id={_APP}")
        conn.execute("PRAGMA main.user_version=1")
        conn.execute("""CREATE TABLE main.increment_state(
            source TEXT NOT NULL, target TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY(source,target))""")
    elif (app != _APP or version != 1 or len(objects) != 1
          or tuple(objects[0]) != ("table", "increment_state")):
        raise ValueError("use an isolated increment journal, not the business or source database")


def _rows(rows):
    if not isinstance(rows, dict) or any(not isinstance(s, str) or not _DIGEST.fullmatch(s)
                                         for pair in rows.items() for s in pair):
        raise ValueError("only digests of derived keys and values may be stored")
    return dict(rows)


def _failure(obj):
    return inc.Failure(obj["step"], tuple(obj["affected"]), obj["resume"]) if obj else None


class Journal:
    """Use a dedicated connection. Savepoints also respect a caller's outer transaction."""

    def __init__(self, conn):
        with _atomic(conn):
            _check(conn, initialize=True)
        self.conn = conn

    def _read(self, source, target):
        inc._id(source)
        inc._id(target)
        _check(self.conn)
        row = self.conn.execute("SELECT body,digest FROM main.increment_state WHERE source=? AND target=?",
                                (source, target)).fetchone()
        if not row:
            return inc.Progress(source, target), 0, {}
        if checksum(row[0]) != row[1]:
            raise ValueError("corrupt increment checkpoint")
        doc = json.loads(row[0])
        data = doc["progress"]
        raw = data["batch"]
        if any((entry["source"], entry["target"]) != (source, target) for entry in (data, raw)):
            raise ValueError("misbound increment checkpoint")
        raw["failure"] = _failure(raw["failure"])
        data.update(batch=inc.Observation(**raw), failure=_failure(data["failure"]))
        return inc.Progress(**data), doc["retries"], _rows(doc["rows"])

    def read(self, source, target):
        return self._read(source, target)[0]

    def status(self, source, target):
        state, retries, _ = self._read(source, target)
        return dict(state.status(), retries=retries)

    def rows(self, source, target):
        return self._read(source, target)[2]

    def observe(self, batch):
        return self._advance(batch, "collect")

    def verify(self, batch, at, *, failure=None):
        return self._advance(batch, "verify", at, failure=failure)

    def apply(self, batch, at, rows, *, failure=None):
        return self._advance(batch, "apply", at, rows=rows, failure=failure)

    def _advance(self, batch, step, at=None, *, rows=None, failure=None):
        if not isinstance(batch, inc.Observation) or type(batch.sequence) is not int:
            raise ValueError("expected a numbered observation")
        with _atomic(self.conn):
            before, retries, retained = self._read(batch.source, batch.target)
            if step == "collect":
                state = before.observe(batch)
            else:
                state = before.result(batch, step, at, failure=failure)
            if step == "apply" and failure is None:
                rows = _rows(rows)
                if rows != retained:
                    if state == before:
                        raise ValueError("inconsistent derived rows for an already applied version")
                    retained = rows
                elif before.updated_at:
                    # A changed source can produce exactly the same business result.
                    state = replace(state, updated_at=before.updated_at)
            if state == before:
                return before
            # Distinct retries of the failed step count, including successful recovery.
            # An identical callback or the first attempt at another step does not.
            if before.failure and before.failure.step == step:
                retries += 1
            body = json.dumps(dict(progress=asdict(state), retries=retries, rows=retained),
                              sort_keys=True, separators=(",", ":"))
            self.conn.execute("""INSERT INTO main.increment_state(source,target,body,digest)
                VALUES (?,?,?,?) ON CONFLICT(source,target) DO UPDATE SET
                body=excluded.body, digest=excluded.digest""",
                (batch.source, batch.target, body, checksum(body)))
            return state
