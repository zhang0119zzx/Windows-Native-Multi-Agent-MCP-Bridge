"""Windows-native process management.

* Executables are resolved from an absolute path or PATH (``.exe``/``.com`` preferred over
  ``.cmd``/``.bat``; PowerShell ``.ps1`` shims and extensionless shell scripts are ignored).
* Processes are always started from an argument list, never from a shell string.
* ``.cmd``/``.bat`` entry points run through cmd.exe, which re-parses arguments, so any
  argument containing cmd metacharacters is rejected (prompts travel over stdin instead).
* Every worker is assigned to a named Job Object with ``KILL_ON_JOB_CLOSE``: cancelling or
  timing out terminates the whole process tree, and if the bridge dies the kernel closes the
  job handle and kills the tree, so no orphans are left behind.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

from ..errors import BridgeError

log = logging.getLogger(__name__)

try:  # pywin32 is a hard dependency on Windows; keep import failures non-fatal elsewhere.
    import pywintypes
    import win32api
    import win32con
    import win32job
    import win32process

    HAS_WIN32 = True
except ImportError:  # pragma: no cover - non-Windows development only
    HAS_WIN32 = False

JOB_OBJECT_QUERY = 0x0004
JOB_OBJECT_TERMINATE = 0x0008
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

EXE_SUFFIXES = (".exe", ".com")
CMD_SUFFIXES = (".cmd", ".bat")
# Characters cmd.exe interprets even inside %* expansion of a batch shim.
CMD_UNSAFE_RE = re.compile(r'["%!^&|<>\r\n\x00]')

MAX_LINE_BYTES = 8 * 1024 * 1024
READ_CHUNK = 64 * 1024


@dataclass(frozen=True)
class ResolvedExecutable:
    path: str
    entry_type: str  # "exe" | "cmd"


def _entry_type(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in EXE_SUFFIXES:
        return "exe"
    if suffix in CMD_SUFFIXES:
        return "cmd"
    return None


def resolve_executable(name_or_path: str) -> ResolvedExecutable | None:
    """Resolve a CLI entry point without invoking a shell."""
    if not name_or_path:
        return None
    expanded = os.path.expanduser(os.path.expandvars(name_or_path))
    if "*" in expanded or "?" in expanded:
        # e.g. %LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe -> newest match (survives app updates)
        anchor = Path(expanded).anchor
        pattern = expanded[len(anchor):]
        matches = [p for p in Path(anchor).glob(pattern) if p.is_file() and _entry_type(p)]
        if not matches:
            return None
        newest = max(matches, key=lambda p: p.stat().st_mtime)
        return ResolvedExecutable(str(newest), _entry_type(newest) or "exe")
    candidate = Path(expanded)
    if candidate.is_absolute() or any(sep in name_or_path for sep in ("\\", "/")):
        options = [candidate] if candidate.suffix else [
            candidate.with_name(candidate.name + ext) for ext in EXE_SUFFIXES + CMD_SUFFIXES
        ]
        for option in options:
            kind = _entry_type(option)
            if kind and option.is_file():
                return ResolvedExecutable(str(option.resolve()), kind)
        return None

    names = [name_or_path] if Path(name_or_path).suffix.lower() in EXE_SUFFIXES + CMD_SUFFIXES else [
        name_or_path + ext for ext in EXE_SUFFIXES + CMD_SUFFIXES
    ]
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        directory = directory.strip().strip('"')
        if not directory:
            continue
        for name in names:
            option = Path(directory) / name
            if option.is_file():
                kind = _entry_type(option)
                if kind:
                    return ResolvedExecutable(str(option), kind)
    return None


def validate_cmd_args(args: list[str]) -> None:
    for arg in args:
        if CMD_UNSAFE_RE.search(arg):
            raise BridgeError(
                "unsafe_argument",
                "argument contains characters that cmd.exe would interpret "
                f"(\" % ! ^ & | < > or newline) and the entry point is a .cmd/.bat shim: {arg[:80]!r}. "
                "Configure the absolute path of the real .exe instead.",
            )


# ---------------------------------------------------------------------------
# Job objects and process inspection
# ---------------------------------------------------------------------------


def job_name_for(task_id: str) -> str:
    return f"Local\\AgentBridge.Job.{task_id}"


class JobObject:
    """A named Job Object that kills every member process when its last handle closes."""

    def __init__(self, name: str | None = None) -> None:
        if not HAS_WIN32:
            raise OSError("Job Objects require pywin32 on Windows")
        self.name = name
        self.handle = win32job.CreateJobObject(None, name or "")
        info = win32job.QueryInformationJobObject(
            self.handle, win32job.JobObjectExtendedLimitInformation
        )
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(
            self.handle, win32job.JobObjectExtendedLimitInformation, info
        )

    def assign(self, pid: int) -> None:
        access = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE
        handle = win32api.OpenProcess(access, False, pid)
        try:
            win32job.AssignProcessToJobObject(self.handle, handle)
        finally:
            win32api.CloseHandle(handle)

    def active_processes(self) -> int:
        info = win32job.QueryInformationJobObject(
            self.handle, win32job.JobObjectBasicAccountingInformation
        )
        return int(info["ActiveProcesses"])

    def terminate(self, exit_code: int = 1) -> None:
        win32job.TerminateJobObject(self.handle, exit_code)

    def close(self) -> None:
        if self.handle is not None:
            try:
                win32api.CloseHandle(self.handle)
            finally:
                self.handle = None


def current_process_in_named_job(name: str) -> bool:
    """True if this process belongs to the named job (jobs are inherited by descendants)."""
    if not HAS_WIN32:
        return False
    try:
        handle = win32job.OpenJobObject(JOB_OBJECT_QUERY, False, name)
    except pywintypes.error:
        return False
    try:
        return bool(win32job.IsProcessInJob(win32api.GetCurrentProcess(), handle))
    except pywintypes.error:
        return False
    finally:
        win32api.CloseHandle(handle)


def terminate_named_job(name: str) -> bool:
    if not HAS_WIN32:
        return False
    try:
        handle = win32job.OpenJobObject(JOB_OBJECT_TERMINATE, False, name)
    except pywintypes.error:
        return False
    try:
        win32job.TerminateJobObject(handle, 1)
        return True
    except pywintypes.error:
        return False
    finally:
        win32api.CloseHandle(handle)


def process_create_time(pid: int) -> float | None:
    """Creation time (epoch seconds) of a live process, used to detect PID reuse."""
    if not HAS_WIN32 or pid <= 0:
        return None
    try:
        handle = win32api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except pywintypes.error:
        return None
    try:
        if win32process.GetExitCodeProcess(handle) != STILL_ACTIVE:
            return None
        return win32process.GetProcessTimes(handle)["CreationTime"].timestamp()
    except pywintypes.error:
        return None
    finally:
        win32api.CloseHandle(handle)


def is_same_process_alive(pid: int | None, created: float | None) -> bool:
    if not pid:
        return False
    actual = process_create_time(pid)
    if actual is None:
        return False
    return created is None or abs(actual - created) < 1.0


def kill_tree_by_pid(pid: int) -> None:
    """Fallback tree kill when no Job Object is available."""
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )


def job_objects_available() -> bool:
    if not HAS_WIN32:
        return False
    try:
        JobObject().close()
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Line reading
# ---------------------------------------------------------------------------


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").rstrip("\r")


async def iter_lines(stream: asyncio.StreamReader, max_line: int = MAX_LINE_BYTES) -> AsyncIterator[str]:
    """Yield UTF-8 lines without the 64 KiB StreamReader line limit; very long lines are cut."""
    buffer = bytearray()
    skipping = False
    while True:
        chunk = await stream.read(READ_CHUNK)
        if not chunk:
            break
        buffer.extend(chunk)
        while True:
            index = buffer.find(b"\n")
            if index < 0:
                break
            line = bytes(buffer[:index])
            del buffer[: index + 1]
            if skipping:
                skipping = False
                continue
            yield _decode(line)
        if len(buffer) > max_line:
            yield _decode(bytes(buffer[:max_line])) + " ...[line truncated by AgentBridge]"
            buffer.clear()
            skipping = True
    if buffer and not skipping:
        yield _decode(bytes(buffer))


# ---------------------------------------------------------------------------
# Managed process
# ---------------------------------------------------------------------------


class ManagedProcess:
    """A child process (and its descendants) owned by one task."""

    def __init__(
        self,
        proc: asyncio.subprocess.Process,
        job: JobObject | None,
        executable: ResolvedExecutable,
    ) -> None:
        self.proc = proc
        self.job = job
        self.executable = executable
        self.create_time = process_create_time(proc.pid)
        self._terminated = False

    @property
    def pid(self) -> int:
        return self.proc.pid

    @classmethod
    async def start(
        cls,
        executable: ResolvedExecutable,
        args: list[str],
        *,
        cwd: str | Path,
        env: dict[str, str] | None = None,
        job_name: str | None = None,
        stdin: bool = True,
    ) -> "ManagedProcess":
        if executable.entry_type == "cmd":
            validate_cmd_args(args)
        cwd_path = Path(cwd)
        if not cwd_path.is_dir():
            raise BridgeError("workspace_error", f"working directory does not exist: {cwd_path}")
        job: JobObject | None = None
        if HAS_WIN32:
            try:
                job = JobObject(job_name)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not create job object (%s); falling back to taskkill", exc)
        try:
            proc = await asyncio.create_subprocess_exec(
                executable.path,
                *args,
                stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(cwd_path),
                env=env,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
        except OSError as exc:
            if job:
                job.close()
            raise BridgeError("process_error", f"failed to start {executable.path}: {exc}") from exc
        if job:
            try:
                job.assign(proc.pid)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not assign pid %s to job (%s); using taskkill fallback", proc.pid, exc)
                job.close()
                job = None
        return cls(proc, job, executable)

    async def write_stdin(self, data: bytes | None) -> None:
        stdin = self.proc.stdin
        if stdin is None:
            return
        try:
            if data:
                stdin.write(data)
                await stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            log.debug("stdin write failed for pid %s: %s", self.pid, exc)
        finally:
            try:
                stdin.close()
            except Exception:  # noqa: BLE001
                pass

    def stdout_lines(self) -> AsyncIterator[str]:
        assert self.proc.stdout is not None
        return iter_lines(self.proc.stdout)

    def stderr_lines(self) -> AsyncIterator[str]:
        assert self.proc.stderr is not None
        return iter_lines(self.proc.stderr)

    async def wait(self) -> int:
        return await self.proc.wait()

    async def terminate_tree(self, wait_seconds: float = 10.0) -> None:
        """Kill the process and every descendant. Safe to call more than once."""
        if not self._terminated:
            self._terminated = True
            if self.job is not None:
                try:
                    self.job.terminate(1)
                except Exception as exc:  # noqa: BLE001
                    log.warning("TerminateJobObject failed (%s); using taskkill", exc)
                    kill_tree_by_pid(self.pid)
            elif self.proc.returncode is None:
                await asyncio.to_thread(kill_tree_by_pid, self.pid)
        if self.proc.returncode is None:
            try:
                await asyncio.wait_for(self.proc.wait(), wait_seconds)
            except TimeoutError:
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass

    def close(self) -> None:
        if self.job is not None:
            self.job.close()
            self.job = None


async def run_simple(
    executable: ResolvedExecutable,
    args: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: float = 20.0,
    env: dict[str, str] | None = None,
) -> tuple[int | None, str, str]:
    """Run a short command (version/auth probes). Returns (exit_code|None on timeout, stdout, stderr)."""
    process = await ManagedProcess.start(
        executable, args, cwd=cwd or Path.cwd(), env=env, stdin=False
    )
    try:
        out_task = asyncio.ensure_future(process.proc.stdout.read())  # type: ignore[union-attr]
        err_task = asyncio.ensure_future(process.proc.stderr.read())  # type: ignore[union-attr]
        try:
            code = await asyncio.wait_for(process.wait(), timeout)
        except TimeoutError:
            code = None
        await process.terminate_tree()
        out, err = await asyncio.gather(out_task, err_task)
        return code, _decode(out).strip(), _decode(err).strip()
    finally:
        process.close()


def which_git() -> str | None:
    return shutil.which("git")
