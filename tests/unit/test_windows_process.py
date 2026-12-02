"""Real-process tests for Windows process management (no agent involved)."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

from agent_bridge.errors import BridgeError
from agent_bridge.processes.windows import (
    JobObject,
    ManagedProcess,
    current_process_in_named_job,
    is_same_process_alive,
    process_create_time,
    resolve_executable,
    run_simple,
    validate_cmd_args,
)

PY = resolve_executable(sys.executable)


def test_resolve_executable_prefers_exe_and_handles_cmd(tmp_path: Path, monkeypatch) -> None:
    d = tmp_path / "bin dir 中文"
    d.mkdir()
    (d / "tool.cmd").write_text("@echo off\r\necho %*\r\n", encoding="utf-8")
    (d / "tool.ps1").write_text("echo hi", encoding="utf-8")
    (d / "tool").write_text("#!/bin/sh", encoding="utf-8")
    monkeypatch.setenv("PATH", str(d))
    found = resolve_executable("tool")
    assert found is not None and found.entry_type == "cmd" and found.path.endswith("tool.cmd")
    (d / "tool.exe").write_bytes(b"MZ")
    assert resolve_executable("tool").path.endswith("tool.exe")
    assert resolve_executable(str(d / "tool.cmd")).entry_type == "cmd"
    assert resolve_executable("missing-tool") is None
    sub = tmp_path / "apps" / "v1"
    sub.mkdir(parents=True)
    (sub / "agent.exe").write_bytes(b"MZ")
    assert resolve_executable(str(tmp_path / "apps" / "*" / "agent.exe")).path.endswith("agent.exe")


@pytest.mark.parametrize("arg", ['a"b', "100%", "x&calc", "a|b", "a>b", "a^b", "line\nbreak", "!x!"])
def test_cmd_shim_rejects_metacharacters(arg: str) -> None:
    with pytest.raises(BridgeError) as exc:
        validate_cmd_args(["ok", arg])
    assert exc.value.code == "unsafe_argument"


def test_cmd_shim_allows_plain_arguments() -> None:
    validate_cmd_args(["exec", "--json", "-C", r"D:\path with space\中文", "sandbox_mode=read-only", "-"])


async def test_cmd_entry_runs_without_shell_injection(tmp_path: Path) -> None:
    shim = tmp_path / "echo args.cmd"
    shim.write_text("@echo off\r\necho ARGS:%*\r\n", encoding="utf-8")
    exe = resolve_executable(str(shim))
    code, out, _ = await run_simple(exe, ["hello", "D:\\a b\\中文"], cwd=tmp_path)
    assert code == 0 and "ARGS:hello" in out
    with pytest.raises(BridgeError):
        await run_simple(exe, ["x & echo INJECTED"], cwd=tmp_path)


async def test_utf8_output_and_cwd_with_spaces_and_chinese(tmp_path: Path) -> None:
    cwd = tmp_path / "工作 目录"
    cwd.mkdir()
    code, out, _ = await run_simple(PY, ["-X", "utf8", "-c", "import os;print('中文✓', os.getcwd())"], cwd=cwd)
    assert code == 0
    assert "中文✓" in out and "工作 目录" in out


async def test_job_object_terminates_grandchildren(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess,sys,time;"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(600)']);"
        f"open(r'{pid_file}','w').write(str(p.pid));"
        "time.sleep(600)"
    )
    proc = await ManagedProcess.start(PY, ["-c", script], cwd=tmp_path, job_name="Local\\AgentBridge.Test." + str(time.time_ns()))
    try:
        for _ in range(100):
            if pid_file.exists() and pid_file.read_text():
                break
            await asyncio.sleep(0.1)
        grandchild = int(pid_file.read_text())
        created = process_create_time(grandchild)
        assert is_same_process_alive(grandchild, created)
        assert proc.job is not None and proc.job.active_processes() >= 2
        await proc.terminate_tree()
        await asyncio.sleep(0.5)
        assert proc.proc.returncode is not None
        assert not is_same_process_alive(grandchild, created)
    finally:
        await proc.terminate_tree()
        proc.close()


async def test_closing_job_handle_kills_tree(tmp_path: Path) -> None:
    """Simulates a bridge crash: the kernel closes the job handle and kills the workers."""
    proc = await ManagedProcess.start(PY, ["-c", "import time;time.sleep(600)"], cwd=tmp_path, job_name=None)
    created = process_create_time(proc.pid)
    assert is_same_process_alive(proc.pid, created)
    proc.close()  # close the only job handle -> KILL_ON_JOB_CLOSE
    for _ in range(50):
        if not is_same_process_alive(proc.pid, created):
            break
        await asyncio.sleep(0.1)
    assert not is_same_process_alive(proc.pid, created)
    await proc.proc.wait()


async def test_child_detects_named_job_membership(tmp_path: Path) -> None:
    name = "Local\\AgentBridge.Job.test_" + str(time.time_ns())
    script = (
        "import sys;sys.path[:0]=[r'%s'];"
        "from agent_bridge.processes.windows import current_process_in_named_job as f;"
        "print('IN_JOB' if f(r'%s') else 'NOT_IN_JOB')"
    ) % (str(Path(__file__).resolve().parents[2] / "src"), name)
    proc = await ManagedProcess.start(PY, ["-c", script], cwd=tmp_path, job_name=name, stdin=False)
    try:
        out = await proc.proc.stdout.read()
        await proc.wait()
        assert b"IN_JOB" in out and b"NOT_IN_JOB" not in out
    finally:
        await proc.terminate_tree()
        proc.close()
    assert current_process_in_named_job(name) is False


def test_job_object_basic() -> None:
    job = JobObject()
    assert job.active_processes() == 0
    job.close()
