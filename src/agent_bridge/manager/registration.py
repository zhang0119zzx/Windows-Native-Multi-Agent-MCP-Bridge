"""Project-level MCP registration of AgentBridge in a supervisor's MCP client.

Writing goes through the existing ``scripts/register-mcp.ps1`` (backup, keeps other MCP servers,
``-Force`` replaces only the agent-bridge entry). Reading the current state is done here in
Python because it is needed on every page view. The file locations below must match the script;
tests/integration/test_manager_registration.py checks that script writes are read back here.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..config import AGENT_ID_RE, PROJECT_ID_RE

SERVER_NAME = "agent-bridge"
REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "register-mcp.ps1"
VENV_PYTHON = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
_FLAGS = {"--supervisor": "supervisor", "--project": "project", "--data-dir": "data_dir", "--config": "config"}


@dataclass(frozen=True)
class ClientSpec:
    kind: str
    label: str
    rel_path: str
    fmt: Literal["json", "toml"]
    reload_hint: str
    notes: tuple[str, ...] = ()
    #: user-level (global) config file relative to the home directory, offered only for clients whose
    #: desktop app may not read the project-level file; None = project level only
    user_rel_path: str | None = None
    user_label: str = ""


CLIENTS: dict[str, ClientSpec] = {
    "kiro": ClientSpec(
        "kiro", "Kiro IDE / kiro-cli", ".kiro/settings/mcp.json", "json",
        "Kiro IDE 检测到 mcp.json 变化会自动重启 agent-bridge；kiro-cli 每次运行时重新加载。",
    ),
    "codex": ClientSpec(
        "codex", "Codex（桌面版 / CLI / IDE 插件）", ".codex/config.toml", "toml",
        "需要新开 Codex 会话（或重启 Codex）才会加载新配置。",
        ("Codex 只为可信项目加载项目级 .codex/config.toml。Manager 不会替你信任项目：请在 Codex 中打开该项目并信任一次。",),
    ),
    "antigravity": ClientSpec(
        "antigravity", "Antigravity（agy / App / IDE）", ".agents/mcp_config.json", "json",
        "agy 每次运行时重新加载；Antigravity App / IDE 需要在 MCP 设置中刷新或重新打开工作区。",
        ("Antigravity 文档：项目级 .agents/mcp_config.json 与全局 ~/.gemini/config/mcp_config.json 对 agy、App、IDE 都有效。"
         "如果 App / IDE 没有加载项目级注册，可使用下方的用户级注册。",
         "headless agy 需要允许 AgentBridge 工具：--settings '{\"permissions\":{\"allow\":[\"mcp(agent-bridge/*)\"]}}'。"),
        user_rel_path=".gemini/config/mcp_config.json",
        user_label="Antigravity 用户级（所有工作区共用）",
    ),
}


def user_config_path(client: str) -> Path | None:
    spec = CLIENTS[client]
    return Path.home() / spec.user_rel_path if spec.user_rel_path else None


def norm(path: str | Path | None) -> str:
    return os.path.normcase(os.path.abspath(str(path))) if path else ""


@dataclass
class Expected:
    supervisor: str
    project: str | None  # None = user-level registration (--project-from-repository)
    data_dir: str
    config: str | None


@dataclass
class RegistrationStatus:
    client: str
    file: Path
    file_exists: bool
    registered: bool = False
    disabled: bool = False
    command: str | None = None
    args: list[str] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)
    mismatches: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def consistent(self) -> bool:
        return self.registered and not self.mismatches and not self.error

    @property
    def command_line(self) -> str:
        return " ".join([self.command or "", *(f'"{a}"' if " " in a else a for a in self.args)]).strip()


def _entry(spec: ClientSpec, path: Path) -> dict[str, Any] | None:
    if spec.fmt == "json":
        text = path.read_text(encoding="utf-8-sig")
        doc = json.loads(text) if text.strip() else {}
        servers = doc.get("mcpServers") if isinstance(doc, dict) else None
    else:
        doc = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        servers = doc.get("mcp_servers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get(SERVER_NAME)
    return entry if isinstance(entry, dict) else None


def read_status(workspace: Path | None, client: str, expected: Expected | None = None, *,
                file: Path | None = None) -> RegistrationStatus:
    """Status of the agent-bridge entry in ``workspace``'s project-level file (or an explicit ``file``)."""
    spec = CLIENTS[client]
    path = file if file is not None else (workspace or Path(".")) / spec.rel_path
    status = RegistrationStatus(client=client, file=path, file_exists=path.is_file())
    if not status.file_exists:
        return status
    try:
        entry = _entry(spec, path)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        status.error = f"无法解析 {path}: {exc}"
        return status
    if entry is None:
        return status
    status.registered = True
    status.disabled = bool(entry.get("disabled")) or entry.get("enabled") is False
    status.command = str(entry.get("command") or "")
    args = entry.get("args") or []
    status.args = [str(a) for a in args] if isinstance(args, list) else []
    for i, arg in enumerate(status.args[:-1]):
        if arg in _FLAGS:
            status.values[_FLAGS[arg]] = status.args[i + 1]
    if "--project-from-repository" in status.args:
        status.values["by_repository"] = "yes"
    if expected:
        status.mismatches = _compare(status, expected)
    return status


def _compare(status: RegistrationStatus, exp: Expected) -> list[str]:
    v = status.values

    def show(key: str) -> str:
        return v.get(key) or "（未设置）"

    out = []
    if v.get("supervisor") != exp.supervisor:
        out.append(f"--supervisor 为 {show('supervisor')}，项目 Supervisor 为 {exp.supervisor}")
    if exp.project is None:
        if v.get("project") or not v.get("by_repository"):
            out.append("用户级注册应使用 --project-from-repository（按任务仓库匹配项目），不应固定 --project；"
                       "否则其他工作区会绕过各自的项目限制")
    elif v.get("project") != exp.project:
        out.append(f"--project 为 {show('project')}，应为 {exp.project}")
    if norm(v.get("data_dir")) != norm(exp.data_dir):
        out.append(f"--data-dir 为 {show('data_dir')}，当前数据目录为 {exp.data_dir}")
    if exp.config and norm(v.get("config")) != norm(exp.config):
        out.append(f"--config 为 {show('config')}，当前配置文件为 {exp.config}")
    if VENV_PYTHON.is_file() and norm(status.command) != norm(VENV_PYTHON):
        out.append(f"启动程序为 {status.command or '（未设置）'}，不是本仓库的 {VENV_PYTHON}")
    if status.disabled:
        out.append("条目被标记为 disabled")
    return out


def codex_trust(workspace: Path) -> str | None:
    """trust_level of the workspace in the user's Codex config (read-only); None = unknown."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    path = home / "config.toml"
    try:
        doc = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return None
    projects = doc.get("projects")
    if not isinstance(projects, dict):
        return "untrusted"
    target = norm(workspace)
    for key, value in projects.items():
        if norm(key) == target and isinstance(value, dict):
            return str(value.get("trust_level") or "untrusted")
    return "untrusted"


def powershell() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


def script_available() -> str | None:
    """None if registration can run, else the reason it cannot."""
    if not SCRIPT.is_file():
        return f"找不到注册脚本 {SCRIPT}"
    if not VENV_PYTHON.is_file():
        return f"找不到 {VENV_PYTHON}（先运行 scripts\\install.ps1）"
    if not powershell():
        return "找不到 PowerShell（pwsh 或 powershell.exe）"
    return None


@dataclass
class ScriptResult:
    ok: bool
    exit_code: int | None
    output: str


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("oem", errors="replace")


async def run_script(
    *, client: str, workspace: Path | None, supervisor: str, project: str | None, data_dir: str,
    config_path: str | None, uninstall: bool, timeout: float = 120, user_file: Path | None = None,
) -> ScriptResult:
    """Run register-mcp.ps1 with an argument array (no shell). Every value is validated first.

    Project level: ``workspace`` + ``project``. User level: ``user_file`` (explicit path, so the file
    the script edits is exactly the one the Manager reads) and the server gets
    --project-from-repository instead of a fixed project."""
    if client not in CLIENTS:
        raise ValueError(f"unknown MCP client {client!r}")
    if not AGENT_ID_RE.match(supervisor) or (project is not None and not PROJECT_ID_RE.match(project)):
        raise ValueError("invalid supervisor or project id")
    if (user_file is None) == (workspace is None):
        raise ValueError("give either a workspace (project level) or a user_file (user level)")
    for value in (str(workspace or ""), str(user_file or ""), data_dir, config_path or ""):
        if any(c in value for c in '"\r\n\x00'):
            raise ValueError(f"unexpected character in path {value!r}")
    if workspace is not None and (not workspace.is_dir() or not project):
        raise ValueError(f"workspace {workspace} does not exist or no project id given")
    problem = script_available()
    if problem:
        return ScriptResult(False, None, problem)
    args = [
        powershell() or "", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
        "-Client", client, "-Supervisor", supervisor, "-DataDir", data_dir, "-Force",
    ]
    if workspace is not None:
        args += ["-Scope", "workspace", "-Workspace", str(workspace), "-Project", project or ""]
    else:
        args += ["-Scope", "user", "-ConfigPath", str(user_file), "-ByRepository"]
    if config_path:
        args += ["-BridgeConfig", config_path]
    if uninstall:
        args.append("-Uninstall")
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return ScriptResult(False, None, f"register-mcp.ps1 did not finish within {timeout:.0f}s")
    return ScriptResult(proc.returncode == 0, proc.returncode, _decode(out).strip())
