"""Run one archived adapter suite with fake upstreams in a disposable process."""
import ipaddress
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


def local_only(event, args):
    if event not in ("socket.connect", "socket.bind", "socket.getaddrinfo"):
        return
    host = args[0] if event == "socket.getaddrinfo" else args[1][0]
    if host == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise RuntimeError("Archived fixtures cannot contact external hosts")


if __name__ == "__main__":
    # check_regression starts each module with a new, empty SPARK_DATA_DIR.
    state = Path(os.environ["SPARK_DATA_DIR"])
    if not state.is_dir() or any(state.iterdir()):
        raise SystemExit("Expected a new empty fixture directory")
    sys.addaudithook(local_only)
    from spark_web import config
    if config.NOTION_ENABLED or config.NOTION_TOKEN:
        raise SystemExit("External integration unexpectedly active")
    with patch.object(config, "NOTION_ENABLED", True):
        unittest.main(module=None)
