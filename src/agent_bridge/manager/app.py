"""AgentBridge Manager web app (Starlette + Jinja2, server-rendered forms).

Security model: listens on 127.0.0.1 only (see cli.py); rejects foreign Host headers (DNS
rebinding); every state-changing request is a POST that must carry this process's CSRF token and a
same-origin Origin/Referer; GET handlers have no side effects; templates auto-escape everything.
"""

from __future__ import annotations

import hmac
import json
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import jinja2
from starlette.applications import Starlette
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__
from ..adapters.registry import AgentRegistry
from ..config import DEFAULT_PROFILE_CHOICES, BridgeConfig
from ..errors import BridgeError
from ..processes.windows import job_objects_available
from ..scheduler.lifecycle import ACTIVE_STATES
from ..scheduler.manager import TaskManager
from ..security.permissions import redact
from ..storage.sqlite import Storage
from ..productivity import policy_advice, productivity_summary
from ..workspace.git_worktree import BRANCH_PREFIX, run_git
from . import services as svc
from .config_store import ConfigStore
from .registration import CLIENTS, read_status, run_script, script_available, user_config_path
from .system import HealthCache, live_instances, windows_info

HERE = Path(__file__).parent
NAV = [
    ("overview", "/", "总览"),
    ("agents", "/agents", "Agents"),
    ("projects", "/projects", "项目"),
    ("tasks", "/tasks", "任务"),
    ("security", "/security", "权限"),
    ("settings", "/settings", "设置"),
]
STATUS_LABELS = {
    "queued": "排队中", "starting": "启动中", "running": "运行中", "succeeded": "成功", "failed": "失败",
    "timed_out": "超时", "cancelled": "已取消", "interrupted": "已中断",
}
RESTART_NOTE = "运行中的任务不受影响；已运行的 MCP Server 需重启（在 MCP Client 中重新连接 agent-bridge）后才会使用新配置。"
FLASH_COOKIE = "ab_flash"


class SecurityHeaders:
    """Pure ASGI middleware adding CSP and related headers to every response."""

    HEADERS = [
        (b"content-security-policy",
         b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; "
         b"frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
        (b"x-frame-options", b"DENY"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"same-origin"),
        (b"cache-control", b"no-store"),
    ]

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + self.HEADERS
            await send(message)

        await self.app(scope, receive, wrapped)


def _localtime(value: str | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value


def _pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _safe_back(value: str | None) -> str | None:
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return None


class ManagerApp:
    def __init__(self, store: ConfigStore, *, port: int, storage: Storage | None = None) -> None:
        self.store = store
        self.port = port
        self.storage = storage or Storage(Path(store.data_dir) / "agent_bridge.sqlite")
        self.csrf_token = secrets.token_urlsafe(32)
        self.instance_id = f"manager_{secrets.token_hex(6)}"
        self.health = HealthCache()
        self.windows = windows_info()
        self.job_objects = job_objects_available()
        self.allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        self._flashes: OrderedDict[str, tuple[str, str]] = OrderedDict()
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(HERE / "templates")), autoescape=True,
                                 undefined=jinja2.StrictUndefined)
        env.filters.update(localtime=_localtime, pretty=_pretty, redact=lambda v: redact(v) if isinstance(v, str) else v)
        env.globals.update(STATUS_LABELS=STATUS_LABELS, PROFILE_LABELS=svc.PROFILE_LABELS, CLIENTS=CLIENTS,
                           PROFILES=DEFAULT_PROFILE_CHOICES)
        self.templates = Jinja2Templates(env=env)

    # ------------------------------------------------------------------ helpers
    def task_manager(self, config: BridgeConfig) -> TaskManager:
        # Never call start(): the Manager must not register as an MCP server instance or recover
        # orphaned tasks. Only query methods and the existing cancel/cleanup paths are used.
        return TaskManager(config, self.storage, AgentRegistry(config), supervisor=None, instance_id=self.instance_id)

    def flash(self, response: Response, level: str, text: str) -> None:
        fid = secrets.token_urlsafe(12)
        self._flashes[fid] = (level, text)
        while len(self._flashes) > 100:
            self._flashes.popitem(last=False)
        response.set_cookie(FLASH_COOKIE, fid, httponly=True, samesite="strict", path="/")

    def redirect(self, url: str, level: str | None = None, text: str | None = None) -> RedirectResponse:
        response = RedirectResponse(url, status_code=303)
        if text:
            self.flash(response, level or "info", text)
        return response

    async def checked_form(self, request: Request) -> FormData:
        origin = request.headers.get("origin")
        if origin:
            if origin not in self.allowed_origins:
                raise HTTPException(403, "请求来源（Origin）校验失败")
        else:
            referer = request.headers.get("referer", "")
            if not any(referer == o or referer.startswith(o + "/") for o in self.allowed_origins):
                raise HTTPException(403, "请求来源（Referer）校验失败")
        form = await request.form()
        token = str(form.get("_csrf") or "")
        if not hmac.compare_digest(token, self.csrf_token):
            raise HTTPException(403, "CSRF Token 校验失败，请刷新页面后重试")
        return form

    def render(self, request: Request, template: str, active: str, *, status_code: int = 200, **context: Any) -> Response:
        state = self.store.state()
        instances = live_instances(self.storage, state.config)
        flash = None
        fid = request.cookies.get(FLASH_COOKIE)
        if fid:
            flash = self._flashes.pop(fid, None)
        base = {
            "version": __version__, "nav": NAV, "active": active, "csrf": self.csrf_token, "flash": flash,
            "config_state": state, "stale_instances": [i for i in instances if i["config_state"] == "stale"],
            "restart_note": RESTART_NOTE, "path": request.url.path,
            "full_path": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
        }
        base.update(context)
        response = self.templates.TemplateResponse(request, template, base, status_code=status_code)
        if fid:
            response.delete_cookie(FLASH_COOKIE, path="/")
        return response

    def need_config(self, request: Request, active: str) -> BridgeConfig | Response:
        state = self.store.state()
        if state.config is None:
            return self.render(request, "config_error.html", active, backups=self.store.backups())
        return state.config

    def action(self, handler: Callable[[Request, FormData], Awaitable[tuple[str | None, str, str]]]):
        async def endpoint(request: Request) -> Response:
            form = await self.checked_form(request)
            back = _safe_back(str(form.get("_back") or "")) or self._referer_path(request) or "/"
            try:
                url, level, text = await handler(request, form)
            except (BridgeError, ValueError) as exc:
                message = exc.message if isinstance(exc, BridgeError) else str(exc)
                return self.redirect(back, "error", message)
            return self.redirect(_safe_back(url) or back, level, text)

        return endpoint

    def _referer_path(self, request: Request) -> str | None:
        referer = request.headers.get("referer", "")
        for origin in self.allowed_origins:
            if referer.startswith(origin + "/"):
                return _safe_back(referer[len(origin):])
        return None

    def warnings(self, config: BridgeConfig, rows: list[dict[str, Any]], instances: list[dict[str, Any]]) -> list[str]:
        out = []
        default = config.security.default_permission_profile
        for row in rows:
            if row["error"]:
                out.append(f"Agent {row['id']} 的 Adapter 无法加载：{row['error']}")
                continue
            if row["enabled"]:
                prof = next((p for p in row["profiles"] if p["name"] == default), None)
                if prof and not prof["ok"]:
                    out.append(f"全局默认权限 {default} 对 Agent {row['id']} 不可用：未指定权限的任务会被拒绝")
            health = row["health"]
            if health and health.get("status") not in ("ok", "disabled"):
                out.append(f"Agent {row['id']} 健康检查：{health.get('status')}（{health.get('detail') or ''}）")
        for row in svc.security_rows(config):
            for option in row["options"]:
                if option.value and option.relevant and option.risk:
                    out.append(f"Agent {row['id']} 已开启「{option.label}」：命令在没有操作系统沙箱的情况下运行")
        stale = [i for i in instances if i["config_state"] == "stale"]
        if stale:
            out.append(f"{len(stale)} 个运行中的 MCP Server 实例仍在使用保存前的配置，重启后生效")
        for project in config.projects.values():
            if not Path(project.path).is_dir():
                out.append(f"项目 {project.display_name} 的路径不存在：{project.path}")
            missing = [w for w in project.workers + ([project.supervisor] if project.supervisor else [])
                       if w not in config.agents]
            if missing:
                out.append(f"项目 {project.display_name} 引用了未配置的 Agent：{missing}")
        return out

    # ------------------------------------------------------------------ pages
    async def overview(self, request: Request) -> Response:
        config = self.need_config(request, "overview")
        if isinstance(config, Response):
            return config
        rows = svc.agent_rows(config, self.health.results)
        _, active_count = self.storage.list_tasks(statuses=[s.value for s in ACTIVE_STATES], limit=1)
        recent, total = self.storage.list_tasks(limit=8)
        instances = live_instances(self.storage, config)
        checked = [r for r in rows if r["health"]]
        return self.render(
            request, "overview.html", "overview",
            windows=self.windows, rows=rows, active_count=active_count, total_tasks=total,
            recent=[self._task_row(config, t) for t in recent], instances=instances,
            warnings=self.warnings(config, rows, instances),
            counts={"configured": len(rows), "enabled": sum(1 for r in rows if r["enabled"]),
                    "available": sum(1 for r in checked if r["health"].get("available")), "checked": len(checked)},
            checked_at=self.health.checked_at,
        )

    def _task_row(self, config: BridgeConfig, t: Any) -> dict[str, Any]:
        pid, pname = svc.project_of(config, t.repository)
        return {"t": t, "project_id": pid, "project": pname, "duration": svc.duration_text(t)}

    async def agents(self, request: Request) -> Response:
        config = self.need_config(request, "agents")
        if isinstance(config, Response):
            return config
        return self.render(request, "agents.html", "agents", rows=svc.agent_rows(config, self.health.results),
                           adapters=svc.adapter_choices(), checked_at=self.health.checked_at)

    async def agent_detail(self, request: Request) -> Response:
        config = self.need_config(request, "agents")
        if isinstance(config, Response):
            return config
        agent_id = request.path_params["agent_id"]
        row = next((r for r in svc.agent_rows(config, self.health.results) if r["id"] == agent_id), None)
        if row is None:
            raise HTTPException(404, f"Agent {agent_id} 不存在")
        models, fetched_at, stale = svc.model_choices(config, agent_id)
        known = {m.get("id") for m in models if isinstance(m, dict)}
        return self.render(request, "agent_detail.html", "agents", row=row, adapters=svc.adapter_choices(),
                           refs=svc.agent_references(config, agent_id), models=models,
                           models_fetched=fetched_at, models_stale=stale,
                           model_is_custom=bool(row["model"]) and row["model"] not in known)

    async def projects(self, request: Request) -> Response:
        config = self.need_config(request, "projects")
        if isinstance(config, Response):
            return config
        items = []
        for pid, project in config.projects.items():
            client = svc.supervisor_client(config, project)
            status = None
            if client:
                status = read_status(Path(project.path), client, svc.expected_registration(config, pid, project))
            items.append({"id": pid, "p": project, "exists": Path(project.path).is_dir(), "client": client, "status": status})
        return self.render(request, "projects.html", "projects", items=items)

    async def project_detail(self, request: Request) -> Response:
        config = self.need_config(request, "projects")
        if isinstance(config, Response):
            return config
        pid = request.path_params["project_id"]
        project = config.projects.get(pid)
        if project is None:
            raise HTTPException(404, f"项目 {pid} 不存在")
        sec = {r["id"]: r for r in svc.security_rows(config)}
        sandbox_notes = [
            {"agent": w, "option": o, "sandbox": sec[w]["sandbox"], "mode": sec[w]["restricted_mode"]}
            for w in project.workers if w in sec for o in sec[w]["options"] if o.relevant
        ]
        client = svc.supervisor_client(config, project)
        regs = svc.registrations(config, pid, project)
        return self.render(
            request, "project_detail.html", "projects", pid=pid, p=project,
            git=await svc.git_status(project.path),
            supervisors=svc.supervisor_choices(config), workers=svc.worker_choices(config),
            registrations=regs, sup_client=client,
            sup_registered=any(r["is_supervisor_client"] and not r["is_user"] and r["status"].registered for r in regs),
            user_row=next((r for r in regs if r["is_user"]), None),
            prompt=svc.supervisor_prompt(config, pid, project),
            placement=svc.PROMPT_PLACEMENT.get(client or "", "Supervisor 的项目规则文件"),
            sandbox_notes=sandbox_notes, windows=self.windows, script_problem=script_available(),
            global_profile=config.security.default_permission_profile,
        )

    async def project_productivity(self, request: Request) -> Response:
        config = self.need_config(request, "projects")
        if isinstance(config, Response):
            return config
        pid = request.path_params["project_id"]
        project = config.projects.get(pid)
        if project is None:
            raise HTTPException(404, f"项目 {pid} 不存在")
        task_type = (request.query_params.get("task_type") or "").strip()[:100] or None
        history = productivity_summary(
            self.storage, str(Path(project.path).resolve()), project.supervisor,
            task_type=task_type, limit=100,
        )
        return self.render(request, "productivity.html", "projects", pid=pid, p=project,
                           policy=policy_advice(project.delegation_policy), history=history,
                           task_type=task_type or "")

    async def tasks(self, request: Request) -> Response:
        config = self.need_config(request, "tasks")
        if isinstance(config, Response):
            return config
        q = request.query_params
        project = q.get("project") or ""
        agent = q.get("agent") or ""
        status = q.get("status") or ""
        try:
            offset = max(int(q.get("offset") or 0), 0)
        except ValueError:
            offset = 0
        repository = config.projects[project].path if project in config.projects else None
        statuses = [status] if status in STATUS_LABELS else None
        agent_filter = agent if agent and svc.AGENT_ID_RE.match(agent) else None
        limit = 50
        records, total = self.storage.list_tasks(agent=agent_filter, statuses=statuses, repository=repository,
                                                 limit=limit, offset=offset)
        agents = sorted(set(config.agents) | {r.agent for r in records})
        return self.render(
            request, "tasks.html", "tasks", rows=[self._task_row(config, t) for t in records], total=total,
            offset=offset, limit=limit, f={"project": project, "agent": agent, "status": status},
            projects=config.projects, agents=agents,
        )

    async def task_detail(self, request: Request) -> Response:
        config = self.need_config(request, "tasks")
        if isinstance(config, Response):
            return config
        task_id = request.path_params["task_id"]
        if not svc.TASK_ID_RE.match(task_id):
            raise HTTPException(404, "Task ID 无效")
        record = self.storage.get_task(task_id)
        if record is None:
            raise HTTPException(404, f"任务 {task_id} 不存在")
        tm = self.task_manager(config)
        q = request.query_params
        tab = q.get("tab") if q.get("tab") in ("overview", "logs", "diff") else "overview"
        try:
            offset = max(int(q.get("offset") or 0), 0)
        except ValueError:
            offset = 0
        ctx: dict[str, Any] = {"r": record, "tab": tab, "duration": svc.duration_text(record),
                               "project": svc.project_of(config, record.repository), "offset": offset,
                               "is_active": record.status in ACTIVE_STATES, "prompt": redact(record.prompt)}
        if tab == "overview":
            ctx["result"] = await tm.result(task_id)
        elif tab == "logs":
            source = q.get("source") if q.get("source") in ("events", "stdout", "stderr") else "events"
            ctx["source"] = source
            ctx["logs"] = tm.logs(task_id, source, offset, 100 if source == "events" else 300, None)
        else:
            try:
                diff = await tm.diff(task_id, "full", offset, 80_000, None)
                ctx["diff"] = diff
                ctx["diff_lines"] = svc.diff_lines(diff.get("diff") or "")
            except BridgeError as exc:
                ctx["diff_error"] = exc.message
        return self.render(request, "task_detail.html", "tasks", **ctx)

    async def security(self, request: Request) -> Response:
        config = self.need_config(request, "security")
        if isinstance(config, Response):
            return config
        return self.render(request, "security.html", "security", rows=svc.security_rows(config), windows=self.windows,
                           sec=config.security, job_objects=self.job_objects,
                           instances=live_instances(self.storage, config))

    async def settings(self, request: Request) -> Response:
        state = self.store.state()
        config = state.config
        return self.render(
            request, "settings.html", "settings", c=config, backups=self.store.backups(),
            saved_data_dir=svc.saved_value(state.text, "bridge", "data_dir"),
            saved_root=svc.saved_value(state.text, "workspace", "root"),
            manager_data_dir=self.store.data_dir, defaults=svc.SETTINGS_DEFAULTS, port=self.port,
        )

    async def healthz(self, request: Request) -> Response:
        return JSONResponse({"app": "agentbridge-manager", "version": __version__})

    # ------------------------------------------------------------------ actions
    def _config(self) -> BridgeConfig:
        return self.store.config()

    async def run_health(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        agent = str(form.get("agent") or "")
        ids = [svc.check_agent_id(agent)] if agent else None
        await self.health.run(self._config(), ids)
        return None, "success", "健康检查完成（CodeBuddy 的登录检测发送一次最小的模型请求，成功结果缓存 1 小时）"

    async def agent_create(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        holder: dict[str, str] = {}
        self.store.edit(lambda doc: holder.update(id=svc.add_agent(doc, dict(form))))
        return f"/agents/{holder['id']}", "success", f"已添加 Agent {holder['id']}。{RESTART_NOTE}"

    async def agent_update(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        agent_id = svc.check_agent_id(request.path_params["agent_id"])
        self.store.edit(lambda doc: svc.update_agent(doc, agent_id, dict(form)))
        self.health.forget(agent_id)
        return f"/agents/{agent_id}", "success", f"已保存 {agent_id}。{RESTART_NOTE}"

    async def agent_models(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        agent_id = svc.check_agent_id(request.path_params["agent_id"])
        record = await svc.refresh_models(self._config(), agent_id)
        models = record["models"]
        detail = f"已读取 {len(models)} 个模型（来自 {agent_id} 的 CLI 自身列表，缓存到数据目录）"
        return f"/agents/{agent_id}", "success", detail

    async def agent_toggle(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        agent_id = svc.check_agent_id(request.path_params["agent_id"])
        enabled = form.get("enabled") == "1"
        self.store.edit(lambda doc: svc.set_agent_enabled(doc, agent_id, enabled))
        self.health.forget(agent_id)
        return None, "success", f"{agent_id} 已{'启用' if enabled else '禁用'}。{RESTART_NOTE}"

    async def agent_delete(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        agent_id = svc.check_agent_id(request.path_params["agent_id"])
        config = self._config()
        self.store.edit(lambda doc: svc.delete_agent(doc, config, agent_id))
        self.health.forget(agent_id)
        return "/agents", "success", (f"已从配置中删除 Agent {agent_id}。没有卸载 CLI，也没有改动其账户、历史记录或用户配置。"
                                      f"{RESTART_NOTE}")

    async def project_create(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        config = self._config()
        pid, values = await svc.add_project_prepare(config, str(form.get("path") or ""), str(form.get("name") or ""))
        self.store.edit(lambda doc: svc.add_project(doc, pid, values))
        return f"/projects/{pid}", "success", f"已添加项目 {values['name']}。下一步：选择 Supervisor 与 Worker，保存后注册 MCP。"

    async def project_update(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        pid = svc.check_project_id(request.path_params["project_id"])
        config = self._config()
        before = config.projects.get(pid)
        self.store.edit(lambda doc: svc.update_project(doc, config, pid, form))
        after = self._config().projects[pid]
        text = "已保存项目配置。"
        if before and before.supervisor != after.supervisor:
            text += (f"Supervisor 已从 {before.supervisor or '（无）'} 改为 {after.supervisor or '（无）'}：需要为新 Supervisor "
                     "点击「注册 MCP」；旧 Supervisor 的注册仍存在时，它启动的 Server 会拒绝派发（supervisor_mismatch），可以在下方卸载。"
                     "选择 Supervisor 不会启动对应的 IDE 或 Agent 会话。")
        else:
            text += "Worker、默认权限及协作策略由该项目的 MCP Server 在启动时读取：" + RESTART_NOTE
        return f"/projects/{pid}", "success", text

    async def project_register(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        pid = svc.check_project_id(request.path_params["project_id"])
        config = self._config()
        project = config.projects.get(pid)
        if project is None:
            raise BridgeError("unknown_project", f"项目 {pid} 不存在")
        client = svc.supervisor_client(config, project)
        if not project.supervisor or not client:
            raise BridgeError("invalid_argument", "请先选择 Supervisor（需要已接入 MCP Client 注册方式的 Agent）并保存")
        result = await run_script(client=client, workspace=Path(project.path), supervisor=project.supervisor, project=pid,
                                  data_dir=config.data_dir, config_path=config.source_path, uninstall=False)
        status = read_status(Path(project.path), client, svc.expected_registration(config, pid, project))
        if not result.ok or not status.consistent:
            detail = "; ".join(status.mismatches) or status.error or ""
            raise BridgeError("registration_failed", f"注册未完成：{detail} {result.output[-800:]}")
        return f"/projects/{pid}", "success", (f"已在 {status.file} 注册 agent-bridge（--supervisor {project.supervisor} "
                                               f"--project {pid}）。{CLIENTS[client].reload_hint}")

    async def project_unregister(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        pid = svc.check_project_id(request.path_params["project_id"])
        client = str(form.get("client") or "")
        if client not in CLIENTS:
            raise BridgeError("invalid_argument", "未知 MCP Client")
        config = self._config()
        project = config.projects.get(pid)
        if project is None:
            raise BridgeError("unknown_project", f"项目 {pid} 不存在")
        before = read_status(Path(project.path), client)
        supervisor = before.values.get("supervisor") or project.supervisor or client
        if not svc.AGENT_ID_RE.match(supervisor):
            supervisor = client
        result = await run_script(client=client, workspace=Path(project.path), supervisor=supervisor, project=pid,
                                  data_dir=config.data_dir, config_path=config.source_path, uninstall=True)
        after = read_status(Path(project.path), client)
        if not result.ok or after.registered:
            raise BridgeError("registration_failed", f"卸载未完成：{result.output[-800:]}")
        return f"/projects/{pid}", "success", (f"已从 {after.file} 删除 agent-bridge（已备份，其他 MCP Server 未改动）。"
                                               f"{CLIENTS[client].reload_hint}")

    def _user_scope_target(self, pid: str) -> tuple[BridgeConfig, Any, str, Path]:
        config = self._config()
        project = config.projects.get(pid)
        if project is None:
            raise BridgeError("unknown_project", f"项目 {pid} 不存在")
        client = svc.supervisor_client(config, project)
        path = user_config_path(client) if client else None
        if not project.supervisor or not client or path is None:
            raise BridgeError("invalid_argument", "该项目的 Supervisor 没有用户级注册选项")
        return config, project, client, path

    async def project_register_user(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        pid = svc.check_project_id(request.path_params["project_id"])
        if form.get("confirm_user_scope") != "yes":
            raise BridgeError("confirmation_required", "用户级注册会修改所有工作区共用的配置文件，请勾选确认后再操作")
        config, project, client, path = self._user_scope_target(pid)
        result = await run_script(client=client, workspace=None, user_file=path, supervisor=project.supervisor or client,
                                  project=None, data_dir=config.data_dir, config_path=config.source_path, uninstall=False)
        row = svc.user_registration_row(config, project, client)
        if not result.ok or not row["status"].consistent:
            detail = "; ".join(row["status"].mismatches) or row["status"].error or ""
            raise BridgeError("registration_failed", f"用户级注册未完成：{detail} {result.output[-800:]}")
        supervised = [p.display_name for p in config.projects.values() if p.supervisor == project.supervisor]
        return f"/projects/{pid}", "success", (
            f"已在用户级配置 {path} 注册 agent-bridge（--supervisor {project.supervisor} --project-from-repository，"
            f"修改前已备份，其他 MCP Server 未改动）。所有工作区共用这一项：任务仓库必须是 Supervisor 为 {project.supervisor} "
            f"的已配置项目（当前：{'、'.join(supervised)}），且只能派发给该项目的 Worker。{CLIENTS[client].reload_hint}")

    async def project_unregister_user(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        pid = svc.check_project_id(request.path_params["project_id"])
        config, project, client, path = self._user_scope_target(pid)
        result = await run_script(client=client, workspace=None, user_file=path, supervisor=project.supervisor or client,
                                  project=None, data_dir=config.data_dir, config_path=config.source_path, uninstall=True)
        if not result.ok or read_status(None, client, file=path).registered:
            raise BridgeError("registration_failed", f"卸载未完成：{result.output[-800:]}")
        return f"/projects/{pid}", "success", f"已从用户级配置 {path} 删除 agent-bridge（已备份，其他 MCP Server 未改动）。"

    async def project_delete(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        pid = svc.check_project_id(request.path_params["project_id"])
        config = self._config()
        project = config.projects.get(pid)
        if project is None:
            raise BridgeError("unknown_project", f"项目 {pid} 不存在")
        registered = [CLIENTS[k].rel_path for k in CLIENTS
                      if read_status(Path(project.path), k).values.get("project") == pid]
        if registered:
            raise BridgeError("project_registered", f"该项目仍有 agent-bridge 注册（{', '.join(registered)}），请先卸载 MCP 注册")
        self.store.edit(lambda doc: svc.delete_project(doc, pid))
        return "/projects", "success", f"已从配置中删除项目 {project.display_name}。仓库文件没有改动。"

    async def task_cancel(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        task_id = svc.check_task_id(request.path_params["task_id"])
        result = await self.task_manager(self._config()).cancel(task_id)
        if result.get("already_finished"):
            return None, "info", f"任务已结束（{result['status']}），无需取消"
        return None, "success", f"已取消任务，状态：{result['status']}。进程树已通过该任务的 Job Object 终止。"

    async def task_cleanup(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        task_id = svc.check_task_id(request.path_params["task_id"])
        config = self._config()
        tm = self.task_manager(config)
        record = tm._get(task_id)
        if not record.is_terminal:
            raise BridgeError("task_active", "任务仍在运行，不能清理")
        delete_branch = form.get("delete_branch") == "on"
        owner = tm._get(record.workspace_owner) if record.workspace_owner else record
        if delete_branch:
            if not owner.branch or not owner.branch.startswith(BRANCH_PREFIX):
                raise BridgeError("workspace_error", "没有可删除的 AgentBridge 分支")
            code, _, _ = await run_git(["merge-base", "--is-ancestor", owner.branch, "HEAD"], owner.repository, check=False)
            if code != 0:
                raise BridgeError("branch_not_merged",
                                  f"分支 {owner.branch} 含有尚未合并到仓库当前 HEAD 的提交；为避免丢失代码，只能保留分支清理 worktree")
        try:
            result = await tm.cleanup(task_id, force=False, delete_branch=delete_branch)
        except BridgeError as exc:
            if exc.code == "workspace_dirty":
                raise BridgeError("workspace_dirty", "worktree 中有未提交的修改（通常是尚未集成的 Worker 结果），已拒绝清理。"
                                  "请先集成或保存这些修改；Manager 不提供强制清理。") from exc
            raise
        actions = "；".join(result.get("actions") or []) or result.get("note") or "无操作"
        return None, "success", f"清理完成：{actions}"

    async def security_default(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        profile = str(form.get("profile") or "")
        self.store.edit(lambda doc: svc.set_default_profile(doc, profile))
        return "/security", "success", f"全局默认权限已改为 {profile}。{RESTART_NOTE}"

    async def security_option(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        agent_id = svc.check_agent_id(request.path_params["agent_id"])
        key = str(form.get("key") or "")
        value = form.get("value") == "1"
        accepted = form.get("accept_risk") == "yes"
        config = self._config()
        self.store.edit(lambda doc: svc.set_security_option(doc, config, agent_id, key, value, accepted))
        state = "开启" if value else "关闭"
        return "/security", "success", f"{agent_id}: {key} 已{state}，已写入 {self.store.path}。{RESTART_NOTE}"

    async def settings_save(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        self.store.edit(lambda doc: svc.save_settings(doc, dict(form)))
        return "/settings", "success", ("设置已保存。并发与超时：新启动的 MCP Server 生效；数据目录与端口：需重启 Manager；"
                                        "已注册 MCP 的 --data-dir 需在项目页「更新 MCP 注册」。" + RESTART_NOTE)

    async def settings_reset(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        self.store.edit(svc.reset_settings)
        return "/settings", "success", "已恢复默认值（修改前已备份）。" + RESTART_NOTE

    async def settings_backup(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        path = self.store.backup()
        if path is None:
            return "/settings", "info", "配置文件尚不存在（使用内置默认），无需备份"
        return "/settings", "success", f"已备份到 {path}"

    async def settings_restore(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        name = str(form.get("name") or "")
        self.store.restore(name)
        self.health.results.clear()
        return "/settings", "success", f"已从 {name} 恢复配置（恢复前的文件也已备份）。{RESTART_NOTE}"

    async def settings_reload(self, request: Request, form: FormData) -> tuple[str | None, str, str]:
        state = self.store.state(force=True)
        if state.config is None:
            return "/settings", "error", f"配置文件无效：{state.error}"
        return "/settings", "success", f"已重新加载 {state.path}"

    # ------------------------------------------------------------------ app
    def build(self) -> Starlette:
        a = self.action
        routes = [
            Route("/", self.overview),
            Route("/healthz", self.healthz),
            Route("/health", a(self.run_health), methods=["POST"]),
            Route("/agents", self.agents),
            Route("/agents", a(self.agent_create), methods=["POST"]),
            Route("/agents/{agent_id}", self.agent_detail),
            Route("/agents/{agent_id}", a(self.agent_update), methods=["POST"]),
            Route("/agents/{agent_id}/toggle", a(self.agent_toggle), methods=["POST"]),
            Route("/agents/{agent_id}/models", a(self.agent_models), methods=["POST"]),
            Route("/agents/{agent_id}/delete", a(self.agent_delete), methods=["POST"]),
            Route("/projects", self.projects),
            Route("/projects", a(self.project_create), methods=["POST"]),
            Route("/projects/{project_id}", self.project_detail),
            Route("/projects/{project_id}/productivity", self.project_productivity),
            Route("/projects/{project_id}", a(self.project_update), methods=["POST"]),
            Route("/projects/{project_id}/register", a(self.project_register), methods=["POST"]),
            Route("/projects/{project_id}/unregister", a(self.project_unregister), methods=["POST"]),
            Route("/projects/{project_id}/register-user", a(self.project_register_user), methods=["POST"]),
            Route("/projects/{project_id}/unregister-user", a(self.project_unregister_user), methods=["POST"]),
            Route("/projects/{project_id}/delete", a(self.project_delete), methods=["POST"]),
            Route("/tasks", self.tasks),
            Route("/tasks/{task_id}", self.task_detail),
            Route("/tasks/{task_id}/cancel", a(self.task_cancel), methods=["POST"]),
            Route("/tasks/{task_id}/cleanup", a(self.task_cleanup), methods=["POST"]),
            Route("/security", self.security),
            Route("/security/default-profile", a(self.security_default), methods=["POST"]),
            Route("/security/agents/{agent_id}/option", a(self.security_option), methods=["POST"]),
            Route("/settings", self.settings),
            Route("/settings", a(self.settings_save), methods=["POST"]),
            Route("/settings/reset", a(self.settings_reset), methods=["POST"]),
            Route("/settings/backup", a(self.settings_backup), methods=["POST"]),
            Route("/settings/restore", a(self.settings_restore), methods=["POST"]),
            Route("/settings/reload", a(self.settings_reload), methods=["POST"]),
            Mount("/static", StaticFiles(directory=str(HERE / "static")), name="static"),
        ]

        async def http_error(request: Request, exc: Exception) -> Response:
            assert isinstance(exc, HTTPException)
            if exc.status_code == 403:
                return PlainTextResponse(f"403 {exc.detail}", status_code=403)
            return self.render(request, "error.html", "", status_code=exc.status_code, code=exc.status_code, detail=exc.detail)

        return Starlette(
            routes=routes,
            middleware=[
                Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"]),
                Middleware(SecurityHeaders),
            ],
            exception_handlers={HTTPException: http_error},
        )


def create_app(store: ConfigStore, *, port: int, storage: Storage | None = None) -> tuple[Starlette, ManagerApp]:
    manager = ManagerApp(store, port=port, storage=storage)
    return manager.build(), manager


__all__ = ["ManagerApp", "create_app"]
