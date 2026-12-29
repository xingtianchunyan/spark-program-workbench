"""Catch accidentally tracked runtime files and high-confidence key material."""
from pathlib import Path
import re
import subprocess
import sys

RUNTIME = {"spark_task_data.json", "spark_project_cache.json", "project_tracking.json",
           "master.key", ".env", "id_rsa", "id_ed25519"}
TOKEN = re.compile(rb"-----BEGIN (?:RSA |OPENSSH |EC |ENCRYPTED )?PRIVATE KEY-----|"
                   rb"gh[pousr]_[a-zA-Z0-9]{36,}|sk-(?:proj-)?[a-zA-Z0-9_-]{40,}")


def blocked(path):
    name = path.name.lower()
    return (name in RUNTIME or ".personal-ai" in path.parts
            or (name.startswith(".env.") and name != ".env.example")
            or name.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".7z"))
            or path.is_symlink() or not path.is_file()
            or bool(TOKEN.search(path.read_bytes())))


if __name__ == "__main__":
    tracked = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    bad = [p for p in tracked if p and blocked(Path(p))]
    for name in bad:
        print("Review tracked file:", name)
    sys.exit(int(bool(bad)))
