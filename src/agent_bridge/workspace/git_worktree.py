"""Git worktree isolation. All git calls use argument lists; refs are validated first."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..errors import BridgeError

log = logging.getLogger(__name__)

GIT_GLOBAL = ["-c", "core.quotepath=false", "-c", "core.longpaths=true", "-c", "color.ui=never"]
BRANCH_PREFIX = "agent/"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_DIFF_BYTES = 32 * 1024 * 1024


@dataclass
class RepoInfo:
    toplevel: Path
    head: str | None
    dirty: bool


def validate_ref(ref: str) -> str:
    ref = ref.strip()
    if not ref or ref.startswith("-") or len(ref) > 200:
        raise BridgeError("invalid_base_ref", f"invalid base_ref {ref!r}")
    # Allow HEAD~1 / HEAD^ style revision suffixes but nothing shell- or option-like.
    if re.search(r"[\x00-\x20\x7f\\]|\.\.|@\{|[?*\[]", ref):
        raise BridgeError("invalid_base_ref", f"invalid characters in base_ref {ref!r}")
    return ref


async def run_git(
    args: list[str], cwd: Path | str, *, timeout: float = 120.0, check: bool = True, max_bytes: int = MAX_DIFF_BYTES
) -> tuple[int, str, str]:
    git = shutil.which("git")
    if not git:
        raise BridgeError("workspace_error", "git executable not found on PATH")
    proc = await asyncio.create_subprocess_exec(
        git,
        *GIT_GLOBAL,
        *args,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise
    stdout = out[:max_bytes].decode("utf-8", errors="replace")
    stderr = err.decode("utf-8", errors="replace").strip()
    if check and proc.returncode != 0:
        raise BridgeError("workspace_error", f"git {' '.join(args[:3])} failed: {stderr[:500]}")
    return proc.returncode or 0, stdout, stderr


class WorktreeManager:
    def __init__(self, root: Path) -> None:
        self.root = root

    # ------------------------------------------------------------------ repository
    async def inspect_repository(self, repository: str) -> RepoInfo:
        path = Path(repository)
        if not path.is_absolute():
            raise BridgeError("invalid_repository", f"repository must be an absolute path: {repository!r}")
        if not path.is_dir():
            raise BridgeError("invalid_repository", f"repository directory does not exist: {repository}")
        code, out, err = await run_git(["rev-parse", "--show-toplevel"], path, check=False)
        if code != 0:
            raise BridgeError("invalid_repository", f"not a git repository: {repository} ({err[:200]})")
        toplevel = Path(out.strip()).resolve()
        _, head, _ = await run_git(["rev-parse", "--verify", "--quiet", "HEAD"], toplevel, check=False)
        _, status, _ = await run_git(["status", "--porcelain", "--untracked-files=normal"], toplevel)
        return RepoInfo(toplevel=toplevel, head=head.strip() or None, dirty=bool(status.strip()))

    async def resolve_commit(self, repository: Path, ref: str) -> str:
        ref = validate_ref(ref)
        code, out, _ = await run_git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], repository, check=False)
        sha = out.strip()
        if code != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            raise BridgeError("invalid_base_ref", f"base_ref {ref!r} does not resolve to a commit")
        return sha

    # ------------------------------------------------------------------ worktrees
    def plan(self, task_id: str) -> tuple[Path, str]:
        return self.root / task_id, f"{BRANCH_PREFIX}{task_id}"

    def is_managed_path(self, workspace: str | Path) -> bool:
        try:
            return Path(workspace).resolve().is_relative_to(self.root.resolve())
        except OSError:
            return False

    async def create(self, repository: Path, task_id: str, base_commit: str) -> tuple[Path, str]:
        path, branch = self.plan(task_id)
        if path.exists():
            raise BridgeError("workspace_error", f"worktree path already exists: {path}")
        code, _, _ = await run_git(["check-ref-format", "--branch", branch], repository, check=False)
        if code != 0:
            raise BridgeError("workspace_error", f"invalid branch name {branch!r}")
        code, _, _ = await run_git(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], repository, check=False)
        if code == 0:
            raise BridgeError("workspace_error", f"branch {branch} already exists; refusing to reuse it")
        self.root.mkdir(parents=True, exist_ok=True)
        await run_git(["worktree", "add", "-b", branch, str(path), base_commit], repository, timeout=600)
        return path, branch

    async def is_dirty(self, workspace: Path) -> bool:
        _, out, _ = await run_git(["status", "--porcelain", "--untracked-files=normal"], workspace)
        return bool(out.strip())

    async def _mark_untracked(self, workspace: Path) -> None:
        _, out, _ = await run_git(["ls-files", "--others", "--exclude-standard", "-z"], workspace)
        files = [f for f in out.split("\0") if f]
        for i in range(0, len(files), 100):
            await run_git(["add", "--intent-to-add", "--", *files[i : i + 100]], workspace)

    async def changed_files(self, workspace: Path, base_commit: str) -> list[dict[str, str]]:
        """Files that differ from base_commit (committed, staged, unstaged and untracked)."""
        await self._mark_untracked(workspace)
        _, out, _ = await run_git(["diff", "--name-status", "-z", "--find-renames", base_commit], workspace)
        parts = [p for p in out.split("\0") if p != ""]
        result: list[dict[str, str]] = []
        i = 0
        while i < len(parts):
            status = parts[i]
            if status[:1] in ("R", "C") and i + 2 < len(parts):
                result.append({"status": status[:1], "path": parts[i + 2], "old_path": parts[i + 1]})
                i += 3
            elif i + 1 < len(parts):
                result.append({"status": status[:1], "path": parts[i + 1]})
                i += 2
            else:
                break
        return result

    async def diff(self, workspace: Path, base_commit: str, *, stat_only: bool = False, paths: list[str] | None = None) -> str:
        await self._mark_untracked(workspace)
        args = ["diff", "--find-renames"]
        if stat_only:
            args.append("--stat=200")
        args.append(base_commit)
        if paths:
            args += ["--", *paths]
        _, out, _ = await run_git(args, workspace, timeout=300)
        return out

    async def remove(self, repository: Path, workspace: Path, branch: str | None, *, force: bool, delete_branch: bool) -> list[str]:
        actions: list[str] = []
        if workspace.exists():
            args = ["worktree", "remove"]
            if force:
                args.append("--force")
            args.append(str(workspace))
            await run_git(args, repository, timeout=300)
            actions.append(f"removed worktree {workspace}")
        await run_git(["worktree", "prune"], repository, check=False)
        if delete_branch and branch:
            if not branch.startswith(BRANCH_PREFIX):
                raise BridgeError("workspace_error", f"refusing to delete non-AgentBridge branch {branch!r}")
            code, _, err = await run_git(["branch", "-D", branch], repository, check=False)
            actions.append(f"deleted branch {branch}" if code == 0 else f"branch {branch} not deleted: {err[:200]}")
        return actions
