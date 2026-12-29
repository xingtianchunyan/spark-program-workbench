"""Compare an offline, checkpointed state backup across two isolated Store starts."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
DB = "spark_workbench.db"
FILES = ("spark_task_data.json", "project_tracking.json", "spark_project_cache.json",
         "spark_pre_review_reference.json")
BOOT = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
def offline(event, args):
    if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system'):
        raise RuntimeError('external operation prohibited')
sys.addaudithook(offline)
from spark_web import storage
if os.path.realpath(storage.__file__) != os.path.join(sys.argv[1], 'spark_web', 'storage.py'):
    raise RuntimeError('Unexpected storage module')
if Path(storage.DB_PATH).resolve() != (Path.cwd() / 'spark_workbench.db').resolve():
    raise RuntimeError('Unexpected storage path')
store = storage.Store()
if sys.argv[2] == "decision-baseline":
    from spark_web import legacy, decision_store
    legacy.recover_meeting_journal(store)
    decision_store.initialize(store)
"""


def start(root, state, *, decision_baseline=False):
    if not (root / "spark_web" / "storage.py").is_file():
        raise ValueError("Incomplete workbench source")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
    env.update(SPARK_DATA_DIR=str(state), HOME=str(state))
    mode = "decision-baseline" if decision_baseline else "store"
    subprocess.run([sys.executable, "-I", "-B", "-c", BOOT, str(root.resolve()), mode],
                   cwd=state, env=env, check=True, timeout=90)


def snapshot(state):
    result = {}
    with closing(sqlite3.connect((state / DB).as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("pragma integrity_check").fetchall() != [("ok",)] or db.execute(
                "pragma foreign_key_check").fetchone():
            raise ValueError("SQLite integrity or foreign key check failed")
        tables = db.execute("select name from sqlite_master where type='table'").fetchall()
        if not {"projects", "tasks", "review_drafts", "meeting_opinions"} <= {t[0] for t in tables}:
            raise ValueError("Incomplete workbench database")
        for (name,) in tables + [("sqlite_master",)]:
            if name.endswith(".json"):
                raise ValueError("Ambiguous SQLite table name")
            sql = 'SELECT * FROM "' + name.replace('"', '""') + '"'
            rows = sorted(sha256(repr(row).encode()).digest() for row in db.execute(sql))
            result[name] = (len(rows), sha256(b"".join(rows)).hexdigest())
    for file in state.glob("*.json"):
        data = file.read_bytes()
        json.loads(data.decode("utf-8-sig"))
        result[file.name] = (1, sha256(data).hexdigest())
    return result


def compare(before, after, label):
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    if changed:
        raise ValueError(label + " changed: " + ", ".join(changed))


def _check_files(source):
    pending = source / ".spark_task_data.json.meeting-pending"
    if pending.is_symlink() or pending.exists():
        raise ValueError("Recover pending minutes on a full offline copy before replay")
    for suffix in ("-wal", "-journal"):
        sidecar = source / (DB + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and sidecar.stat().st_size):
            raise ValueError("Use a checkpointed offline copy")
    for name in (DB, *FILES):
        file = source / name
        if file.is_symlink() or not file.is_file():
            raise ValueError("Missing or linked backup file: " + name)


def copy_backup(source, state):
    """Copy only the five known business files, never the live runtime directory."""
    _check_files(source)
    for name in (DB, *FILES):
        shutil.copyfile(source / name, state / name)
    _check_files(source)
    for name in (DB, *FILES):
        with (source / name).open("rb") as a, (state / name).open("rb") as b:
            while chunk := b.read(1024 * 1024):
                if a.read(len(chunk)) != chunk:
                    raise ValueError("Backup changed during copy: " + name)
            if a.read(1):
                raise ValueError("Backup changed during copy: " + name)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return sha256(_canonical(value).encode("utf-8")).hexdigest()


def expect_decision_baseline(state):
    """Independently derive only the v0 decision rows on the trusted oracle copy."""
    with closing(sqlite3.connect(state / DB)) as db, db:
        if db.execute("SELECT 1 FROM meta WHERE key='decision_head:v1'").fetchone():
            # Existing versions must not be reset to a baseline during upgrade.
            return
        if db.execute("SELECT 1 FROM meta WHERE key GLOB 'decision_doc:v1:*' "
                      "OR key GLOB 'decision_revision:v1:*'").fetchone():
            raise ValueError("Partial decision migration without a head")
        data = json.loads((state / FILES[0]).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("meetings", []), list):
            raise ValueError("Invalid meetings")
        meetings = data.get("meetings", [])
        refs, documents, ids = [], {}, set()
        for meeting in meetings:
            if not isinstance(meeting, dict):
                raise ValueError("Invalid meeting")
            identity = meeting.get("id")
            identity = "" if identity is None else str(identity).strip()
            if identity:
                if identity in ids:
                    raise ValueError("Duplicate meeting ID")
                ids.add(identity)
            ref = _digest(meeting)
            # Identical historical documents can share storage, but each occurrence
            # must remain in the ordered list, including old entries without IDs.
            refs.append(ref)
            documents["decision_doc:v1:" + ref] = _canonical(meeting)
        revision = dict(version=0, documents=refs, digest=_digest(meetings), audit_id=None, previous="")
        documents["decision_revision:v1:0"] = _canonical(revision)
        documents["decision_head:v1"] = "0"
        db.executemany("INSERT INTO meta(key,value) VALUES(?,?)", documents.items())


def replay(source, baseline=None, *, decision_baseline=False,
           expected_change: Callable[[Path], None] | None = None):
    """Check exact migration against an independently prepared copy, never a field allowlist.

    Only a trusted test can supply the expectation. No code is read from backup files.
    Unplanned changes, extra schema objects or any second-boot drift fail the run.
    """
    options = {}
    if decision_baseline:
        if expected_change is not None:
            raise ValueError("Select one migration plan")
        expected_change = expect_decision_baseline
        options["decision_baseline"] = True
    with tempfile.TemporaryDirectory() as temp:
        state = Path(temp)
        copy_backup(source.resolve(), state)
        original = snapshot(state)
        if baseline:
            start(baseline, state)
            compare(original, snapshot(state), "baseline")
        expected = original
        if expected_change is not None:
            with tempfile.TemporaryDirectory() as oracle:
                planned = Path(oracle)
                copy_backup(state, planned)
                expected_change(planned)
                expected = snapshot(planned)
        start(ROOT, state, **options)
        first = snapshot(state)
        compare(expected, first, "boot 1")
        start(ROOT, state, **options)
        compare(first, snapshot(state), "boot 2")
        return {k: v[0] for k, v in first.items() if k != 'sqlite_master' and k not in FILES}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--baseline", type=Path, help="Trusted previous source root")
    parser.add_argument("--decision-baseline", action="store_true",
                        help="Verify the exact minutes v0 migration and a second idempotent boot")
    args = parser.parse_args()
    print(json.dumps(replay(args.backup, args.baseline, decision_baseline=args.decision_baseline),
                     sort_keys=True))
