"""Build and exercise a UI-only fallback from two *trusted local Git trees*.

The original reader can drop inherited decisions after new-style comments.
Never deploy that reader against an upgraded volume. Pause review writes and
preserve all later edits before switching to the fallback. No deployment or
production state is involved here; the replay uses disposable committee data.
"""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STATIC = "spark_web/static/"
# See Dockerfile. Never copy a working tree, a volume, or an entire Git archive.
BUILD = {
    "Dockerfile", ".dockerignore", "spark_task_tracker.py", "build_knowledge_index.py",
    "committee_phrasing_skill.md", "spark_web/spark_web/setup.py",
    "deploy/railway/Caddyfile", "deploy/railway/start.py",
    "deploy/railway/requirements-mcp.txt", "deploy/railway/wallet-auth/browser.js",
    "deploy/railway/wallet-auth/verify.js", "deploy/railway/wallet-auth/package.json",
    "deploy/railway/wallet-auth/package-lock.json",
}
RETIRED = {"notion.py", "notion_preview.py", "notion_confirmation.py", "workflows.py"}


def included(name):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or path.as_posix() != name:
        raise ValueError("Invalid source path")
    if name in BUILD:
        return True
    if any(part.startswith(".") for part in path.parts):
        return False
    if name.startswith(STATIC):
        return path.suffix in {".css", ".js", ".html"} and path.name != "wallet-auth.js"
    if name.startswith(("knowledge/", "spark_web/mbabel/", "spark_web/personas/")):
        return path.suffix in {".txt", ".md", ".json"} or name == "spark_web/mbabel/LICENSE"
    return path.parent == Path("spark_web") and path.suffix == ".py" and path.name not in RETIRED


def git(repo, *args):
    # Prevent a surrounding hook (e.g., a temporary index) from selecting another tree.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.check_output(["git", *args], cwd=repo, env=env)


def export(repo, revision, target):
    """Resolve once. Only materialize allowlisted, regular Git blobs."""
    tree = git(repo, "rev-parse", "--verify", "--end-of-options", revision + "^{tree}").decode().strip()
    archive = git(repo, "archive", "--format=tar", tree, "--", "spark_web", "knowledge", *sorted(BUILD))
    target.mkdir()
    with tarfile.open(fileobj=BytesIO(archive), mode="r:") as tar:
        for entry in tar:
            if entry.isdir() or not included(entry.name):
                continue
            if not entry.isfile():
                raise ValueError("Unexpected link or special file in source")
            out = target / entry.name
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("xb") as dest:
                shutil.copyfileobj(tar.extractfile(entry), dest)
    for name in BUILD | {STATIC + "app.js", STATIC + "index.html", "spark_web/server.py"}:
        if not (target / name).is_file():
            raise ValueError(f"Incomplete source: {name}")
    return tree


def compose(baseline, candidate, target):
    """Combine newly exported trees only. Never overwrite a prepared directory."""
    target.mkdir(mode=0o700)
    for name in candidate.rglob("*"):
        rel = name.relative_to(candidate)
        if name.is_file() and not rel.as_posix().startswith(STATIC):
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(name, dest)
    shutil.copytree(baseline / STATIC, target / STATIC)


# Each reader imports only one server version. No production environment or network.
BOOT = """
import sys, os
from pathlib import Path
def offline(event, args):
    if event in ('os.system', 'subprocess.Popen'):
        raise RuntimeError('external process')
    if event in ('socket.bind', 'socket.connect') and args[1][0] != '127.0.0.1':
        raise RuntimeError('external network')
sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
from spark_web import storage
if Path(storage.__file__).resolve() != Path(sys.argv[1]) / 'spark_web/storage.py':
    raise RuntimeError('wrong source')
if Path(storage.DB_PATH).resolve().parent != Path.cwd():
    raise RuntimeError('wrong data root')
"""
WRITE = """
sys.path.insert(1, sys.argv[2])
from test_review_cutover import ReviewHandoff
test = ReviewHandoff()
try:
    test.exercise(Path(sys.argv[3]))
finally:
    test.doCleanups()
"""
READ = """
import sqlite3, json
from spark_web import agenda_rounds, weekly_minutes
conn = sqlite3.connect(Path(sys.argv[3]).as_uri() + '?mode=ro&immutable=1', uri=True)
conn.row_factory = sqlite3.Row
week = '2027-01-06'
print(json.dumps({
    'items': agenda_rounds.effective(conn, '11308', week),
    'minutes': weekly_minutes.resolutions(conn, week)
}, sort_keys=True))
conn.close()
"""


def run(source, program, db, cellcat):
    with tempfile.TemporaryDirectory() as tmp:
        env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT") if k in os.environ}
        env.update(HOME=tmp, SPARK_DATA_DIR=tmp, SPARK_NOTION_MODE="off", SPARK_MCP_ENABLED="0",
                   SPARK_CELLCAT_TOPIC=str(cellcat.resolve()))
        return subprocess.check_output([sys.executable, "-I", "-B", "-c", BOOT + program, str(source),
                                        str(ROOT / "tests"), str(db)],
                                       cwd=tmp, timeout=90, env=env, text=True)


def build(baseline, candidate, output, cellcat):
    if output.is_symlink() or output.exists():
        raise FileExistsError(output)
    if not output.parent.is_dir():
        raise FileNotFoundError(output.parent)
    if not cellcat.is_file():
        raise FileNotFoundError(cellcat)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old, new, fallback = (root / n for n in ("baseline", "candidate", "fallback"))
        trees = dict(ui=export(ROOT, baseline, old), backend=export(ROOT, candidate, new))
        compose(old, new, fallback)
        db = root / "candidate.db"
        run(new, WRITE, db, cellcat)
        before = sha256(db.read_bytes()).digest()
        views = [json.loads(run(src, READ, db, cellcat)) for src in (old, new, fallback)]
        if before != sha256(db.read_bytes()).digest() or views[1] != views[2]:
            raise ValueError("Stop: post-upgrade opinions or minutes changed during fallback")
        run(fallback, WRITE, root / "fallback.db", cellcat)
        totals = [sum(bool(r["decision"]) for r in v["items"]) for v in views]
        if totals[1:] != [3, 3]:
            raise ValueError("Stop: missing votes")
        # Publish only the deployable source, never the replay database or credentials.
        shutil.copytree(fallback, output)
        return dict(trees=trees, votes=dict(zip(("baseline", "candidate", "fallback"), totals)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="previous trusted Git tree or commit")
    parser.add_argument("--candidate", required=True, help="trusted candidate Git tree or commit")
    parser.add_argument("--cellcat", type=Path, required=True, help="merged public Talk capture through floor 23")
    parser.add_argument("output", type=Path, help="new local directory outside the runtime volume")
    print(json.dumps(build(**vars(parser.parse_args())), sort_keys=True))
