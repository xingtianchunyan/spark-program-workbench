"""Offline server startup and review-state preflight. Uses checkpointed backup copies only.

No external credentials, wallet login, HTTP listener, notification or background job.
A successful comparison is necessary but does not authorize deployment.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import check_upgrade as upgrade

START = """
import contextlib, io, os, sys
from pathlib import Path
from unittest.mock import patch
root, at = sys.argv[1:]
sys.path.insert(0, root)
def offline(event, args):
    if event.startswith("socket.") or event in {"os.system", "subprocess.Popen"}:
        raise RuntimeError("external operation prohibited")
sys.addaudithook(offline)
from spark_web import server, storage
if Path(server.__file__).resolve() != Path(root) / 'spark_web/server.py':
    raise RuntimeError("unexpected server")
if Path(storage.DB_PATH).resolve() != Path.cwd() / 'spark_workbench.db':
    raise RuntimeError("unexpected database")
class NoListener:
    def __init__(self, address, handler):
        self.server_address = address
    def serve_forever(self):
        if server._RECOVERY_REQUIRED:
            raise RuntimeError("startup requires recovery")
        with server.STORE.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            server._records(connection=conn)
            server._current_agenda(connection=conn)
    def server_close(self):
        pass
sys.argv = ["spark_web.server", "--no-browser"]
with patch.object(server, "ThreadingHTTPServer", NoListener),         patch.object(server.threading.Thread, "start", lambda self: None),         patch.object(storage, "utcnow", return_value=at), patch.object(server, "utcnow", return_value=at),         contextlib.redirect_stdout(io.StringIO()):
    server.main()
"""


def inventory(state):
    counts = Counter()
    with closing(sqlite3.connect((state / upgrade.DB).as_uri() + "?mode=ro", uri=True)) as db:
        for topic, week, raw in db.execute("SELECT topic_id,week,data FROM agenda_rounds"):
            info = json.loads(raw)
            for row in info.get("inherited", []):
                if not row.get("decision"):
                    continue
                counts["inherited"] += 1
                current = db.execute(
                    "SELECT 1 FROM meeting_opinions WHERE topic_id=? AND week=? AND username=?",
                    (topic, week, row["username"])).fetchone()
                if current:
                    counts["overlaps_for_review"] += 1
        for raw, in db.execute("SELECT value FROM meta WHERE key GLOB 'committee_event:*'"):
            counts["period_" + json.loads(raw).get("status", "other")] += 1
        counts["live_meetings"] = db.execute("SELECT COUNT(*) FROM live_meeting").fetchone()[0]
        for name in ("meeting_opinions", "async_minutes", "review_drafts", "sync_jobs"):
            counts[name] = db.execute("SELECT COUNT(*) FROM " + name).fetchone()[0]
    return dict(counts)


def inspect(source, baseline, at):
    if datetime.fromisoformat(at).utcoffset() is None:
        raise ValueError("a timestamp with a UTC offset is required")
    with TemporaryDirectory() as tmp:
        with TemporaryDirectory() as ref:
            state, oracle = Path(tmp), Path(ref)
            upgrade.copy_backup(source, state)
            original = upgrade.snapshot(state)
            overview = inventory(state)
            upgrade.copy_backup(state, oracle)
            upgrade.expect_decision_baseline(oracle)
            expected = upgrade.snapshot(oracle)
            env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
            env.update(SPARK_DATA_DIR=tmp, HOME=tmp, SPARK_NOTION_MODE="off", SPARK_MCP_ENABLED="0")
            for name, root in (("baseline", baseline), ("candidate", upgrade.ROOT), ("restart", upgrade.ROOT)):
                subprocess.run([sys.executable, "-I", "-B", "-c", START, str(root.resolve()), at],
                               cwd=state, env=env, check=True, timeout=100)
                upgrade.compare(expected, upgrade.snapshot(state), name)
            if overview != inventory(state):
                raise ValueError("review inventory changed during boot")
            return dict(as_of=at, inventory=overview,
                        initialized_metadata=expected["meta"][0] - original["meta"][0],
                        baseline_and_two_candidate_boots="ok")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--at", required=True, help="simulated startup time, including offset")
    args = parser.parse_args()
    print(json.dumps(inspect(**vars(args)), sort_keys=True))
