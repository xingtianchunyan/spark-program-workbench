"""Compatibility import for the older nested setup module."""
from ..setup import LOG_PATH, cli, main, write_env, write_failure_log

__all__ = ["LOG_PATH", "cli", "main", "write_env", "write_failure_log"]

if __name__ == "__main__":
    raise SystemExit(cli())
