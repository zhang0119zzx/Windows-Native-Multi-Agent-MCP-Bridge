"""Page data and configuration changes for AgentBridge Manager (no HTTP here).

Everything is derived from the real configuration, adapter registry, database and files; when a
value cannot be determined it is reported as unknown rather than guessed.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.toml_document import TOMLDocument

from ..adapters.base import BaseAgentAdapter
from ..adapters.registry import ADAPTERS, AgentRegistry, load_adapter_class
from ..config import (
    AGENT_ID_RE,
    DEFAULT_MANAGER_PORT,
    DEFAULT_PROFILE_CHOICES,
    DELEGATION_POLICIES,
    EFFORT_NAME_RE,
    MODEL_NAME_RE,
    PROJECT_ID_RE,
    AgentConfig,
    BridgeConfig,
    BridgeSettings,
    ProjectConfig,
    WorkspaceSettings,
)
from ..errors import BridgeError
from ..models import TaskRecord, iso, utcnow
from ..productivity import policy_advice
from ..security.permissions import ensure_no_dangerous_args, redact_obj
from ..workspace.git_worktree import WorktreeManager, run_git
from .config_store import agents_table, child, set_value
from .registration import CLIENTS, REPO_ROOT, Expected, codex_trust, norm, read_status, user_config_path

TASK_ID_RE = re.compile(r"^task_\d{14}_[0-9a-f]{8}$")
_ADAPTER_REF_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(:[A-Za-z_][A-Za-z0-9_]*)?$")

PROFILE_LABELS = {
    "read_only": "read_only（只读分析）",
    "workspace_write": "workspace_write（在 worktree 中改代码）",
    "restricted_exec": "restricted_exec（改代码 + 白名单命令）",
}


def check_agent_id(agent_id: str) -> str:
    if not AGENT_ID_RE.match(agent_id or ""):
        raise BridgeError("invalid_argument", f"Agent ID {agent_id!r} 无效：1–32 个字符，只能包含 a-z 0-9 - _")
    return agent_id


def check_project_id(project_id: str) -> str:
    if not PROJECT_ID_RE.match(project_id or ""):
        raise BridgeError("invalid_argument", f"项目 ID {project_id!r} 无效")
    return project_id


def check_task_id(task_id: str) -> str:
    if not TASK_ID_RE.match(task_id or ""):
        raise BridgeError("invalid_argument", f"Task ID {task_id!r} 无效")
    return task_id


def _clean_text(value: str | None, what: str, limit: int = 500) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if len(value) > limit or any(ord(c) < 32 for c in value):
        raise BridgeError("invalid_argument", f"{what} 含有非法字符或过长")
    return value


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------


def profile_status(adapter: BaseAgentAdapter, config: BridgeConfig, profile: str) -> tuple[bool, str]:
    """Whether a task with this profile would pass the bridge's dispatch-time argument checks."""
    try:
        args = adapter.permission_args(profile) + list(adapter.config.extra_args)
        ensure_no_dangerous_args(args, config.security.allow_dangerous_flags, f"agent {adapter.agent_id!r}")
        return True, ""
    except BridgeError as exc:
        return False, f"[{exc.code}] {exc.message}"


def adapter_choices() -> list[dict[str, Any]]:
    items = []
    for name, cls in sorted(ADAPTERS.items()):
        items.append({
            "name": name,
            "cls": f"{cls.__module__}:{cls.__name__}",
            "default_executable": cls.default_executable,
            "mcp_client": cls.mcp_client if cls.mcp_client in CLIENTS else None,
        })
    return items


def agent_rows(config: BridgeConfig, health: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    registry = AgentRegistry(config)
    rows = []
    for agent_id, entry in registry.entries.items():
        adapter = entry.adapter
        resolved = adapter.resolve() if adapter else None
        row: dict[str, Any] = {
            "id": agent_id,
            "adapter": entry.config.adapter or agent_id,
            "enabled": entry.config.enabled,
            "error": entry.error,
            "executable": entry.config.executable,
            "default_executable": adapter.default_executable if adapter else None,
            "resolved": resolved.path if resolved else None,
            "max_concurrent_tasks": entry.config.max_concurrent_tasks,
            "model": entry.config.model,
            "reasoning_effort": entry.config.reasoning_effort,
            "context_window": entry.config.context_window,
            # which knobs the adapter can honour, and what the CLI would use when unset
            "tuning": adapter.tuning_support().model_dump() if adapter else None,
            "cli_defaults": adapter.cli_defaults() if adapter else {},
            "mcp_client": adapter.mcp_client if adapter and adapter.mcp_client in CLIENTS else None,
            "health": health.get(agent_id),
            "extra_args": redact_obj(list(entry.config.extra_args)),
            "permission_args": redact_obj(dict(entry.config.permission_args)),
            "options": redact_obj(dict(entry.config.options)),
            "capabilities": adapter.capabilities().model_dump() if adapter else None,
            "sandbox": adapter.sandbox_info() if adapter else None,
            "profiles": [],
        }
        if adapter:
            try:
                # Exactly the argv the dispatcher will add for this agent's configured values.
                row["tuning_args"] = adapter.tuning_args(entry.config.model, entry.config.reasoning_effort,
                                                         entry.config.context_window)
                row["tuning_error"] = None
            except BridgeError as exc:
                row["tuning_args"] = None
                row["tuning_error"] = f"[{exc.code}] {exc.message}"
            for profile in DEFAULT_PROFILE_CHOICES:
                ok, reason = profile_status(adapter, config, profile)
                row["profiles"].append({"name": profile, "ok": ok, "reason": reason,
                                        "enforcement": adapter.describe_enforcement(profile)})
        rows.append(row)
    return rows


def _agent_fields(form: dict[str, str], agent_id: str) -> dict[str, Any]:
    adapter = (form.get("adapter") or "").strip()
    if adapter == "__custom__":
        adapter = (form.get("adapter_custom") or "").strip()
    if not adapter or not _ADAPTER_REF_RE.match(adapter):
        raise BridgeError("invalid_argument", "请选择 Adapter，或填写 package.module:ClassName")
    try:
        adapter_cls = load_adapter_class(adapter)
    except BridgeError as exc:
        raise BridgeError(
            "adapter_not_available",
            f"Adapter {adapter!r} 无法加载：{exc.message}。需要先完成 Adapter 接入（实现 BaseAgentAdapter 并注册，"
            "见 docs/configuration.md「新增 Agent」），再添加该 Agent。",
        ) from exc
    try:
        limit = int(form.get("max_concurrent_tasks") or 1)
    except ValueError as exc:
        raise BridgeError("invalid_argument", "并发上限必须是整数") from exc
    model = _clean_text(form.get("model"), "模型名", 200)
    if model == "__custom__":
        # the picker's "自定义…" option reveals a text field; the value itself comes from there
        model = _clean_text(form.get("model_custom"), "模型名", 200)
    if model and not MODEL_NAME_RE.match(model):
        raise BridgeError("invalid_argument", f"模型名含有非法字符：{model!r}")
    effort = _clean_text(form.get("reasoning_effort"), "思考强度", 32)
    if effort and not EFFORT_NAME_RE.match(effort):
        raise BridgeError("invalid_argument", f"思考强度取值不合法：{effort!r}（小写字母、数字、- 或 _）")
    raw_window = (form.get("context_window") or "").strip()
    try:
        window = int(raw_window) if raw_window else None
    except ValueError as exc:
        raise BridgeError("invalid_argument", "上下文窗口必须是整数（token 数）") from exc
    if window is not None and not 1000 <= window <= 10_000_000:
        raise BridgeError("invalid_argument", "上下文窗口必须在 1000–10000000 之间")
    # Same rules the dispatcher applies: a knob the CLI cannot honour is refused here, not at run time.
    probe = adapter_cls(agent_id, AgentConfig(adapter=adapter, model=model, reasoning_effort=effort,
                                              context_window=window), BridgeConfig())
    probe.check_tuning(model, effort, window)
    return {
        "adapter": adapter,
        "executable": _clean_text(form.get("executable"), "可执行文件"),
        "max_concurrent_tasks": limit,
        "model": model,
        "reasoning_effort": effort,
        "context_window": window,
        "enabled": form.get("enabled") == "on",
    }


def add_agent(doc: TOMLDocument, form: dict[str, str]) -> str:
    agent_id = check_agent_id((form.get("agent_id") or "").strip())
    fields = _agent_fields(form, agent_id)
    agents = agents_table(doc)
    if agent_id in agents:
        raise BridgeError("invalid_argument", f"Agent {agent_id!r} 已存在")
    table = tomlkit.table()
    for key in ("enabled", "adapter", "executable", "max_concurrent_tasks", "model", "reasoning_effort", "context_window"):
        set_value(table, key, fields[key])
    agents[agent_id] = table
    return agent_id


def update_agent(doc: TOMLDocument, agent_id: str, form: dict[str, str]) -> None:
    agents = agents_table(doc)
    if agent_id not in agents:
        raise BridgeError("unknown_agent", f"Agent {agent_id!r} 不存在")
    fields = _agent_fields(form, agent_id)
    table = agents[agent_id]
    for key in ("enabled", "adapter", "executable", "max_concurrent_tasks", "model", "reasoning_effort", "context_window"):
        set_value(table, key, fields[key])


def set_agent_enabled(doc: TOMLDocument, agent_id: str, enabled: bool) -> None:
    agents = agents_table(doc)
    if agent_id not in agents:
        raise BridgeError("unknown_agent", f"Agent {agent_id!r} 不存在")
    agents[agent_id]["enabled"] = enabled


# ---------------------------------------------------------------------------
# Model catalog (read from the CLI itself, cached on disk: listing models takes seconds)
# ---------------------------------------------------------------------------

MODELS_CACHE_FILE = "models-cache.json"
#: after this age the Manager marks the list as stale (it still works; the user can refresh)
MODELS_STALE_SECONDS = 7 * 24 * 3600


def models_cache_path(config: BridgeConfig) -> Path:
    return config.data_path / MODELS_CACHE_FILE


def read_models_cache(config: BridgeConfig) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(models_cache_path(config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_models_cache(config: BridgeConfig, cache: dict[str, Any]) -> None:
    path = models_cache_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def model_choices(config: BridgeConfig, agent_id: str) -> tuple[list[dict[str, Any]], str | None, bool]:
    """(models, fetched_at, stale) for one agent, from the on-disk cache (never runs the CLI)."""
    entry = read_models_cache(config).get(agent_id)
    if not isinstance(entry, dict) or not isinstance(entry.get("models"), list):
        return [], None, False
    fetched_at = entry.get("fetched_at") if isinstance(entry.get("fetched_at"), str) else None
    stale = False
    if fetched_at:
        try:
            from datetime import datetime, timezone

            age = (datetime.now(timezone.utc) - datetime.fromisoformat(fetched_at)).total_seconds()
            stale = age > MODELS_STALE_SECONDS
        except ValueError:
            stale = True
    return entry["models"], fetched_at, stale


async def refresh_models(config: BridgeConfig, agent_id: str) -> dict[str, Any]:
    """Ask the agent's CLI for its model list and cache it. Slow (2-8 s): only from an explicit action."""
    registry = AgentRegistry(config)
    entry = registry.get(agent_id)
    if entry.adapter is None:
        raise BridgeError("config_error", f"Agent {agent_id!r} 的 Adapter 无法加载：{entry.error}")
    models = await entry.adapter.available_models()
    if not models:
        raise BridgeError(
            "capability_not_supported",
            f"{agent_id}（{entry.config.adapter or agent_id}）没有可用的模型列表命令；请直接手填模型名",
        )
    record = {"fetched_at": iso(utcnow()), "models": models}
    cache = read_models_cache(config)
    cache[agent_id] = record
    write_models_cache(config, cache)
    return record


def agent_references(config: BridgeConfig, agent_id: str) -> list[str]:
    refs = []
    for project in config.projects.values():
        if project.supervisor == agent_id:
            refs.append(f"{project.display_name}（Supervisor）")
        if agent_id in project.workers:
            refs.append(f"{project.display_name}（Worker）")
    return refs


def delete_agent(doc: TOMLDocument, config: BridgeConfig, agent_id: str) -> None:
    refs = agent_references(config, agent_id)
    if refs:
        raise BridgeError("agent_in_use", f"Agent {agent_id!r} 仍被项目使用：{'、'.join(refs)}。请先修改这些项目。")
    agents = agents_table(doc)
    if agent_id not in agents:
        raise BridgeError("unknown_agent", f"Agent {agent_id!r} 不存在")
    del agents[agent_id]


def set_security_option(doc: TOMLDocument, config: BridgeConfig, agent_id: str, key: str, value: bool, accepted: bool) -> None:
    """Only keys the agent's adapter declares in security_options() can be written."""
    registry = AgentRegistry(config)
    entry = registry.get(agent_id)
    if entry.adapter is None:
        raise BridgeError("config_error", f"Agent {agent_id!r} 的 Adapter 无法加载：{entry.error}")
    options = {o.key: o for o in entry.adapter.security_options()}
    if key not in options:
        raise BridgeError("invalid_argument", f"{key!r} 不是 Agent {agent_id!r} 可在界面修改的安全选项")
    if value and value != options[key].default and options[key].requires_confirmation and not accepted:
        raise BridgeError("confirmation_required", "开启前必须阅读风险提示并勾选确认")
    agent_table = agents_table(doc)[agent_id]
    child(agent_table, "options")[key] = value


# ---------------------------------------------------------------------------
# Security / settings
# ---------------------------------------------------------------------------


def set_default_profile(doc: TOMLDocument, profile: str) -> None:
    if profile not in DEFAULT_PROFILE_CHOICES:
        raise BridgeError("invalid_argument", f"未知权限档位 {profile!r}")
    child(doc, "security")["default_permission_profile"] = profile


def security_rows(config: BridgeConfig) -> list[dict[str, Any]]:
    registry = AgentRegistry(config)
    rows = []
    for agent_id, entry in registry.entries.items():
        adapter = entry.adapter
        row: dict[str, Any] = {"id": agent_id, "adapter": entry.config.adapter or agent_id, "error": entry.error,
                               "enabled": entry.config.enabled, "profiles": [], "options": [], "sandbox": None, "notes": []}
        if adapter:
            row["sandbox"] = adapter.sandbox_info()
            row["notes"] = adapter.capabilities().notes
            row["options"] = adapter.security_options()
            for profile in DEFAULT_PROFILE_CHOICES:
                ok, reason = profile_status(adapter, config, profile)
                row["profiles"].append({"name": profile, "ok": ok, "reason": reason,
                                        "enforcement": adapter.describe_enforcement(profile)})
            row["restricted_mode"] = restricted_mode(row)
        rows.append(row)
    return rows


def restricted_mode(row: dict[str, Any]) -> str:
    profile = next((p for p in row["profiles"] if p["name"] == "restricted_exec"), None)
    if profile is None:
        return "未知"
    if not profile["ok"]:
        return "不可用：派发 restricted_exec 会被拒绝"
    available = (row.get("sandbox") or {}).get("available")
    if available is True:
        return "可用：CLI 权限规则 + 操作系统沙箱"
    if available is False:
        return "可用：仅 CLI 权限规则（命令白名单），没有操作系统沙箱"
    return "可用（操作系统隔离情况未知）"


SETTINGS_DEFAULTS: dict[str, Any] = {
    "max_concurrent_tasks": BridgeSettings.model_fields["max_concurrent_tasks"].default,
    "default_timeout_seconds": BridgeSettings.model_fields["default_timeout_seconds"].default,
    "auto_cleanup": WorkspaceSettings.model_fields["auto_cleanup"].default,
    "port": DEFAULT_MANAGER_PORT,
}


def _abs_dir(value: str | None, what: str) -> str | None:
    value = _clean_text(value, what)
    if value is None:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise BridgeError("invalid_argument", f"{what}必须是绝对路径：{value}")
    return value


def save_settings(doc: TOMLDocument, form: dict[str, str]) -> None:
    try:
        concurrency = int(form.get("max_concurrent_tasks") or 0)
        timeout = int(form.get("default_timeout_seconds") or 0)
        port = int(form.get("port") or 0)
    except ValueError as exc:
        raise BridgeError("invalid_argument", "并发数、超时与端口必须是整数") from exc
    bridge = child(doc, "bridge")
    bridge["max_concurrent_tasks"] = concurrency
    bridge["default_timeout_seconds"] = timeout
    set_value(bridge, "data_dir", _abs_dir(form.get("data_dir"), "数据目录"))
    workspace = child(doc, "workspace")
    set_value(workspace, "root", _abs_dir(form.get("worktree_root"), "Worktree 根目录"))
    workspace["auto_cleanup"] = form.get("auto_cleanup") == "on"
    child(doc, "manager")["port"] = port


def reset_settings(doc: TOMLDocument) -> None:
    bridge = child(doc, "bridge")
    bridge["max_concurrent_tasks"] = SETTINGS_DEFAULTS["max_concurrent_tasks"]
    bridge["default_timeout_seconds"] = SETTINGS_DEFAULTS["default_timeout_seconds"]
    set_value(bridge, "data_dir", None)
    workspace = child(doc, "workspace")
    set_value(workspace, "root", None)
    workspace["auto_cleanup"] = SETTINGS_DEFAULTS["auto_cleanup"]
    child(doc, "manager")["port"] = SETTINGS_DEFAULTS["port"]


def saved_value(text: str, section: str, key: str) -> Any:
    """Value literally present in the saved file (None = not set, built-in default applies)."""
    try:
        import tomllib

        return tomllib.loads(text).get(section, {}).get(key)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def supervisor_choices(config: BridgeConfig) -> list[dict[str, Any]]:
    registry = AgentRegistry(config)
    items = []
    for agent_id, entry in registry.entries.items():
        client = entry.adapter.mcp_client if entry.adapter else None
        items.append({"id": agent_id, "client": client if client in CLIENTS else None, "enabled": entry.config.enabled,
                      "error": entry.error})
    return items


def worker_choices(config: BridgeConfig) -> list[dict[str, Any]]:
    registry = AgentRegistry(config)
    return [{"id": a, "enabled": e.config.enabled, "ok": e.adapter is not None, "error": e.error}
            for a, e in registry.entries.items()]


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")[:48]
    return slug if slug and PROJECT_ID_RE.match(slug) else "project"


async def add_project_prepare(config: BridgeConfig, path_text: str, name: str | None) -> tuple[str, dict[str, Any]]:
    """Validate a repository path; returns (project id, table values). Does not write."""
    path_text = _clean_text(path_text, "项目路径") or ""
    if not path_text:
        raise BridgeError("invalid_argument", "请填写本地 Git 仓库的绝对路径")
    if not Path(path_text).is_absolute():
        raise BridgeError("invalid_argument", f"项目路径必须是绝对路径：{path_text}")
    info = await WorktreeManager(config.worktrees_path).inspect_repository(path_text)
    toplevel = info.toplevel
    if norm(toplevel) != norm(path_text):
        raise BridgeError("invalid_argument", f"{path_text} 不是仓库根目录；仓库根目录是 {toplevel}")
    for pid, project in config.projects.items():
        if norm(project.path) == norm(toplevel):
            raise BridgeError("invalid_argument", f"该仓库已添加为项目 {project.display_name}（{pid}）")
    base = _slug(toplevel.name)
    project_id, n = base, 2
    while project_id in config.projects:
        project_id, n = f"{base}-{n}", n + 1
    values = {"name": _clean_text(name, "项目名称", 100) or toplevel.name, "path": str(toplevel), "workers": []}
    return project_id, values


def add_project(doc: TOMLDocument, project_id: str, values: dict[str, Any]) -> None:
    projects = child(doc, "projects", super_table=True)
    if project_id in projects:
        raise BridgeError("invalid_argument", f"项目 {project_id!r} 已存在")
    table = tomlkit.table()
    table["name"] = values["name"]
    table["path"] = values["path"]
    table["workers"] = values["workers"]
    projects[project_id] = table


def update_project(doc: TOMLDocument, config: BridgeConfig, project_id: str, form: Any) -> None:
    projects = child(doc, "projects", super_table=True)
    if project_id not in projects:
        raise BridgeError("unknown_project", f"项目 {project_id!r} 不存在")
    supervisor = (form.get("supervisor") or "").strip() or None
    if supervisor:
        check_agent_id(supervisor)
        choice = next((c for c in supervisor_choices(config) if c["id"] == supervisor), None)
        if choice is None:
            raise BridgeError("invalid_argument", f"Supervisor {supervisor!r} 未配置")
        if not choice["client"]:
            raise BridgeError("invalid_argument", f"{supervisor} 的 MCP Client 注册方式尚未接入，不能在 Manager 中设为 Supervisor")
    workers = [check_agent_id(w) for w in form.getlist("workers")]
    known = {c["id"] for c in worker_choices(config)}
    unknown = [w for w in workers if w not in known]
    if unknown:
        raise BridgeError("invalid_argument", f"未配置的 Agent：{unknown}")
    if supervisor and supervisor in workers:
        raise BridgeError("invalid_argument", f"Supervisor {supervisor} 不能同时作为本项目的 Worker（不允许调度自身）")
    profile = (form.get("default_permission_profile") or "").strip() or None
    if profile and profile not in DEFAULT_PROFILE_CHOICES:
        raise BridgeError("invalid_argument", f"未知权限档位 {profile!r}")
    table = projects[project_id]
    set_value(table, "name", _clean_text(form.get("name"), "项目名称", 100))
    set_value(table, "supervisor", supervisor)
    table["workers"] = list(dict.fromkeys(workers))
    set_value(table, "default_permission_profile", profile)
    # Older forms/clients may omit the field: preserve an existing preference.
    if "delegation_policy" in form:
        policy = str(form.get("delegation_policy") or "").strip()
        if policy not in DELEGATION_POLICIES:
            raise BridgeError("invalid_argument", f"未知协作策略 {policy!r}")
        set_value(table, "delegation_policy", policy)


def delete_project(doc: TOMLDocument, project_id: str) -> None:
    projects = child(doc, "projects", super_table=True)
    if project_id not in projects:
        raise BridgeError("unknown_project", f"项目 {project_id!r} 不存在")
    del projects[project_id]


def expected_registration(config: BridgeConfig, project_id: str, project: ProjectConfig) -> Expected | None:
    if not project.supervisor:
        return None
    return Expected(supervisor=project.supervisor, project=project_id, data_dir=config.data_dir, config=config.source_path)


def supervisor_client(config: BridgeConfig, project: ProjectConfig) -> str | None:
    if not project.supervisor:
        return None
    choice = next((c for c in supervisor_choices(config) if c["id"] == project.supervisor), None)
    return choice["client"] if choice else None


def registrations(config: BridgeConfig, project_id: str, project: ProjectConfig) -> list[dict[str, Any]]:
    """Status of the agent-bridge entry in every known MCP client's project-level file."""
    workspace = Path(project.path)
    expected = expected_registration(config, project_id, project)
    sup_client = supervisor_client(config, project)
    rows = []
    for kind, spec in CLIENTS.items():
        status = read_status(workspace, kind, expected if kind == sup_client else None)
        if status.registered and kind != sup_client:
            other = status.values.get("project")
            if other == project_id:
                status.mismatches.append(
                    f"该注册的 Supervisor 为 {status.values.get('supervisor')!r}，不是当前项目 Supervisor；"
                    "该 Server 会拒绝派发（supervisor_mismatch），建议卸载"
                )
        rows.append({
            "client": kind, "spec": spec, "status": status, "is_supervisor_client": kind == sup_client,
            "trust": codex_trust(workspace) if kind == "codex" and status.registered else None,
            "is_user": False, "label": spec.label, "path_label": spec.rel_path,
        })
    if sup_client and user_config_path(sup_client):
        rows.append(user_registration_row(config, project, sup_client))
    return rows


#: older per-app user-level files; after Antigravity's migration they are links to ~/.gemini/config/mcp_config.json
LEGACY_USER_FILES = {"antigravity": (".gemini/antigravity/mcp_config.json", ".gemini/antigravity-ide/mcp_config.json")}


def user_registration_row(config: BridgeConfig, project: ProjectConfig, client: str) -> dict[str, Any]:
    spec = CLIENTS[client]
    path = user_config_path(client)
    expected = Expected(supervisor=project.supervisor or client, project=None, data_dir=config.data_dir,
                        config=config.source_path)
    status = read_status(None, client, expected, file=path)
    for rel in LEGACY_USER_FILES.get(client, ()):
        legacy = Path.home() / rel
        if legacy.is_file() and not legacy.is_symlink() and read_status(None, client, file=legacy).registered:
            status.mismatches.append(
                f"旧位置 {legacy} 中还有一个 agent-bridge 条目（Manager 不管理该文件，可能没有项目限制），请手动删除")
    return {"client": client, "spec": spec, "status": status, "is_supervisor_client": True, "trust": None,
            "is_user": True, "label": spec.user_label, "path_label": str(path)}


async def git_status(path: str) -> dict[str, Any]:
    if not Path(path).is_dir():
        return {"ok": False, "error": "目录不存在"}
    try:
        _, out, _ = await run_git(["status", "--porcelain=v1", "-b", "--untracked-files=normal"], path, timeout=30)
        _, head, _ = await run_git(["log", "-1", "--format=%h %s"], path, timeout=30, check=False)
    except BridgeError as exc:
        return {"ok": False, "error": exc.message}
    lines = out.splitlines()
    branch = lines[0][3:] if lines and lines[0].startswith("## ") else "?"
    return {"ok": True, "branch": branch, "dirty": len(lines) - 1 if lines else 0, "head": head.strip()}


def supervisor_prompt(config: BridgeConfig, project_id: str, project: ProjectConfig) -> str:
    agents_md = REPO_ROOT / "AGENTS.md"
    body = ""
    if agents_md.is_file():
        lines = agents_md.read_text(encoding="utf-8").splitlines()
        # drop the template title and the "copy this file" note
        body_lines = [ln for ln in lines if not ln.startswith("> ")]
        if body_lines and body_lines[0].startswith("# "):
            body_lines = body_lines[1:]
        body = "\n".join(body_lines).strip()
    workers = ", ".join(project.workers) or "（未选择）"
    profile = project.default_permission_profile or f"{config.security.default_permission_profile}（全局默认）"
    header = (
        f"# AgentBridge Supervisor 规则：{project.display_name}\n\n"
        f"- 项目：`{project.path}`（AgentBridge 项目 ID `{project_id}`）\n"
        f"- 你的身份（Supervisor）：`{project.supervisor or '（未选择）'}`\n"
        f"- 可派发的 Worker：{workers}。AgentBridge 会拒绝派发给其他 Agent（`worker_not_allowed`）。\n"
        f"- 未指定 `permission_profile` 时使用：`{profile}`\n"
        f"- 项目协作策略（建议，不改变权限）：`{project.delegation_policy}`。{policy_advice(project.delegation_policy)['guidance']}\n"
        "- 决定派发后，先调用 `list_agents` 确认 Worker 当前是否可派发、支持哪些权限档位。\n"
    )
    return f"{header}\n{body}\n" if body else header


PROMPT_PLACEMENT = {
    "codex": "项目根目录的 AGENTS.md",
    "kiro": ".kiro/steering/agent-bridge-supervisor.md",
    "antigravity": "Antigravity 的项目规则文件",
}


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def project_of(config: BridgeConfig, repository: str) -> tuple[str | None, str]:
    for pid, project in config.projects.items():
        if norm(project.path) == norm(repository):
            return pid, project.display_name
    return None, Path(repository).name or repository


def duration_text(record: TaskRecord) -> str:
    from ..scheduler.manager import TaskManager

    seconds = TaskManager._duration(record)
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def diff_lines(text: str) -> list[tuple[str, str]]:
    out = []
    for line in text.splitlines():
        if line.startswith(("diff --git", "index ", "--- ", "+++ ", "new file", "deleted file", "similarity", "rename ")):
            kind = "meta"
        elif line.startswith("@@"):
            kind = "hunk"
        elif line.startswith("+"):
            kind = "add"
        elif line.startswith("-"):
            kind = "del"
        else:
            kind = "ctx"
        out.append((kind, line))
    return out
