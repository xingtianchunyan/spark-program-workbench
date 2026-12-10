from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .runtime_control import NO_WINDOW


def _git(root: Path, *args: str, error: str, timeout: int = 15) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=timeout,
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never"),
        )
    except FileNotFoundError as exc:
        raise RuntimeError("未找到 Git，请安装 Git for Windows 并重新打开启动器。") from exc
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{error}（Git 操作超时）。") from None
    if result.returncode:
        raise RuntimeError(error)
    return result.stdout.strip()


def _main_head(root: Path) -> str:
    branch = _git(root, "symbolic-ref", "--quiet", "HEAD", error="当前处于分离 HEAD，请先切换到 main。")
    if branch != "refs/heads/main":
        raise RuntimeError("请先在 Git 中切换到 main；当前分支和本地修改已保留。")
    return _git(root, "rev-parse", "--verify", "HEAD", error="无法读取本机 main 提交。")


def fetch_main(root: Path) -> tuple[str, str] | None:
    """Inspect origin/main without applying it to the working tree."""
    clone_error = "请从 Git 克隆的工作台根目录运行启动器；解压版无法自动拉取代码。"
    top = _git(root, "rev-parse", "--show-toplevel", error=clone_error)
    if Path(top).resolve() != root.resolve():
        raise RuntimeError(clone_error)
    previous = _main_head(root)
    operation_paths = _git(
        root, "rev-parse", "--git-path", "MERGE_HEAD", "--git-path", "rebase-merge",
        "--git-path", "rebase-apply", "--git-path", "CHERRY_PICK_HEAD", "--git-path", "REVERT_HEAD",
        "--git-path", "sequencer", error="无法读取 Git 操作状态。",
    )
    if any((root / path).exists() for path in operation_paths.splitlines()):
        raise RuntimeError("当前有未完成的 Git 操作，请先完成或取消，再拉取。")
    ref = "refs/remotes/origin/main"
    _git(root, "fetch", "--no-tags", "origin", f"refs/heads/main:{ref}", timeout=45,
         error="无法获取 origin/main，请检查网络、GitHub 访问权限和远端配置。")
    latest = _git(root, "rev-parse", "--verify", ref, error="无法读取 origin/main 提交。")
    counts = _git(root, "rev-list", "--left-right", "--count", f"{previous}...{latest}",
                  error="无法比较本机 main 和 origin/main。")
    ahead, behind = map(int, counts.split())
    if not behind:
        return None
    if ahead:
        raise RuntimeError("本机 main 和 origin/main 都有独有提交，已保留本地提交；请先在 Git 中合并。")
    return previous, latest


def apply_main(root: Path, previous: str, latest: str) -> None:
    if _main_head(root) != previous:
        raise RuntimeError("本机 main 已变化，请重新检查更新。")
    _git(root, "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", latest,
         error="Git 无法安全更新；请检查与上游重叠的本地修改、同名文件或未完成的 Git 操作。")


def restore_main(root: Path, previous: str, latest: str) -> None:
    if _main_head(root) != latest:
        raise RuntimeError("本机 main 已变化，已暂停自动回退。")
    # A non-forced checkout preserves unrelated index and worktree edits, and
    # resets the branch only if the checkout succeeds.
    _git(root, "checkout", "--no-overwrite-ignore", "-B", "main", previous,
         error="Git 无法在保留当前修改的情况下回退；请检查本地工作区。")
