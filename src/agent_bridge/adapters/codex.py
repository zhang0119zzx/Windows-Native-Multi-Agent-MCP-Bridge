"""OpenAI Codex CLI adapter (``codex exec --json``).

Verified on this machine with codex-cli 0.171.0-alpha (see docs/agent-compatibility.md):
JSONL events ``thread.started`` / ``turn.started`` / ``item.*`` / ``turn.completed`` /
``turn.failed`` / ``error``; ``codex login status`` is a quota-free auth probe;
``-c mcp_servers.<name>.enabled=false`` errors for names that are not configured, so the
adapter checks ``codex mcp list --json`` first.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from .. import __version__
from ..models import AgentCapabilities, AgentEvent, FailureKind, QuotaInfo, QuotaWindow, RunOutcome
from ..processes.jsonrpc import JsonRpcClient
from ..processes.windows import ResolvedExecutable, run_simple
from .base import (
    BaseAgentAdapter,
    CommandSpec,
    ParseState,
    RunRequest,
    classify_error_text,
    clip,
    epoch_iso,
    parse_json_line,
    percent,
    validate_session_id,
)

log = logging.getLogger(__name__)
_SAFE_SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _window_label(minutes: Any) -> str:
    if minutes == 300:
        return "5 小时窗口"
    if minutes == 10080:
        return "每周"
    if isinstance(minutes, int) and minutes > 0:
        return f"{minutes // 60} 小时窗口" if minutes % 60 == 0 else f"{minutes} 分钟窗口"
    return "窗口"


def codex_quota(result: dict[str, Any]) -> QuotaInfo:
    """Only rate-limit numbers are kept; account ids and upsell texts are dropped."""
    limits = result.get("rateLimits") if isinstance(result.get("rateLimits"), dict) else {}
    windows = []
    for key in ("primary", "secondary"):
        window = limits.get(key)
        if not isinstance(window, dict):
            continue
        used = percent(window.get("usedPercent"))
        windows.append(QuotaWindow(
            label=_window_label(window.get("windowDurationMins")),
            remaining_percent=None if used is None else max(0.0, round(100 - used, 1)),
            resets_at=epoch_iso(window.get("resetsAt")),
        ))
    credits = limits.get("credits") if isinstance(limits.get("credits"), dict) else {}
    if credits.get("unlimited"):
        windows.append(QuotaWindow(label="Credits", remaining="无限"))
    elif credits.get("hasCredits"):
        windows.append(QuotaWindow(label="Credits", remaining=f"余额 {credits.get('balance')}"))
    notes = []
    plan = limits.get("planType")
    if plan:
        notes.append(f"套餐 {plan}")
    resets = result.get("rateLimitResetCredits") if isinstance(result.get("rateLimitResetCredits"), dict) else {}
    if isinstance(resets.get("availableCount"), int) and resets["availableCount"] > 0:
        notes.append(f"有 {resets['availableCount']} 次免费额度重置可用（在 Codex 中使用）")
    exhausted = result.get("ordinaryUsageAllowed") is False or bool(limits.get("rateLimitReachedType"))
    return QuotaInfo(supported=True, source="codex app-server account/rateLimits/read", windows=windows,
                     exhausted=exhausted, note="；".join(notes) or None)


class CodexAdapter(BaseAgentAdapter):
    adapter_name = "codex"
    default_executable = "codex"
    # The Codex desktop app ships and auto-updates its own CLI. A `codex` on PATH installed with
    # npm can be much older (0.46 on the reference machine) and unable to read ~/.codex/config.toml.
    preferred_executables = [r"%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe"]
    default_permission_args = {
        "read_only": ["-c", "sandbox_mode=read-only", "-c", "approval_policy=never"],
        "workspace_write": ["-c", "sandbox_mode=workspace-write", "-c", "approval_policy=never"],
        "restricted_exec": ["-c", "sandbox_mode=workspace-write", "-c", "approval_policy=never"],
    }
    enforcement = {
        "read_only": {
            "cli": "sandbox_mode=read-only, approval_policy=never",
            "os": "Codex Windows sandbox blocks writes (enforced by Codex, not by AgentBridge)",
        },
        "workspace_write": {
            "cli": "sandbox_mode=workspace-write, approval_policy=never",
            "os": "Codex Windows sandbox limits writes to the worktree and %TEMP%; commands run sandboxed without network",
        },
        "restricted_exec": {
            "cli": "same as workspace_write: Codex runs build/test commands inside its sandbox, no approvals",
            "os": "Codex Windows sandbox: writes limited to the worktree plus %TEMP%; no network. The elevated sandbox runs "
                  "as a separate Windows user, so toolchains installed under your user profile (e.g. per-user Python) are not visible",
        },
    }
    mcp_client = "codex"
    #: codex exec has no --effort/--context-window flags; both are config overrides (-c key=value).
    #: Values verified with codex-cli 0.173: `codex debug models` lists supported_reasoning_levels
    #: low/medium/high/xhigh/max/ultra for the gpt-6.x catalog (no minimal/none), and each model
    #: reports its own context window (272000 or 500000 on this machine).
    effort_values = ("low", "medium", "high", "xhigh", "max", "ultra")
    #: Values that actually take effect: codex clamps the override to the model's
    #: max_context_window (872000 for every model in the current catalog) before the 95% factor,
    #: so anything above 872000 would be silently reduced. Raise this (or use extra_args) when a
    #: newer catalog reports a larger ceiling.
    context_window_range = (8_000, 872_000)
    #: largest max_context_window in the gpt-6.x catalog (`codex debug models`, 2026-12-03). Only
    #: used to flag a contradictory model_auto_compact_token_limit in the CLI's own config.
    max_context_window_hint = 872_000
    context_window_note = ("Codex 的 model_context_window；同时把 model_auto_compact_token_limit 设为窗口的 80%，"
                           "否则自动压缩会晚于缩小后的窗口触发。超过模型上限（本机全部 872000）的部分会被钳制，"
                           "运行时再按 95% 生效（最多 828400）；`codex debug models` 可查每个模型的默认窗口与上限")
    model_switch = ("-m",)

    def _effort_args_template(self) -> list[str]:
        return ["-c", "model_reasoning_effort=<level>"]

    def _context_window_args_template(self) -> list[str]:
        return ["-c", "model_context_window=<tokens>"]

    def effort_args(self, effort: str) -> list[str]:
        return ["-c", f'model_reasoning_effort="{effort}"']

    def context_window_args(self, tokens: int) -> list[str]:
        return ["-c", f"model_context_window={tokens}",
                "-c", f"model_auto_compact_token_limit={int(tokens * 0.8)}"]

    def cli_defaults(self) -> dict[str, Any]:
        """Read the values codex itself would use, so "unset" is not reported as "unknown"."""
        import tomllib

        home = os.environ.get("CODEX_HOME")
        path = (Path(home).expanduser() if home else Path.home() / ".codex") / "config.toml"
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            return {"note": f"未设置；无法读取 Codex 自己的配置 {path}（{type(exc).__name__}），因此实际取值未知"}
        out: dict[str, Any] = {"source": f"Codex 自身配置 {path}"}
        for key in ("model", "reasoning_effort", "context_window"):
            value = data.get(f"model_{key}" if key != "model" else "model")
            if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
                out[key] = value
        if isinstance(out.get("context_window"), int):
            # The file value is what codex *assumes*; the session is then capped by the model's
            # max_context_window and the 95% effective factor (observed: 1000000 in the file ->
            # 828400 reported in the rollout, i.e. 872000 * 0.95).
            ceiling = min(out["context_window"], self.max_context_window_hint) * 0.95
            note = ("这是 Codex 配置里写的假设窗口；超过模型硬上限的部分无效，运行时按 min(配置, 上限) × 95% 生效"
                    f"（本机所有模型上限均为 872000，即最多 {int(872_000 * 0.95)}）。不写这一项则回落到模型默认窗口"
                    "（gpt-6.2-sol 为 500000，×95% = 475000），`codex debug models` 可查每个模型的两个窗口")
            compact = data.get("model_auto_compact_token_limit")
            if isinstance(compact, int) and compact > ceiling:
                note += (f"；model_auto_compact_token_limit={compact} 高于实际可用窗口约 {int(ceiling)}，"
                         "自动压缩不会触发")
            out["context_window_note"] = note
        return out

    async def available_models(self, timeout: float = 40.0) -> list[dict[str, Any]]:
        """``codex debug models``: the CLI's own catalog (no model call, ~1 s)."""
        exe = self.resolve()
        if exe is None:
            raise BridgeError("cli_not_found", f"executable {self.executable_name!r} not found")
        code, out, err = await run_simple(exe, ["debug", "models"], timeout=timeout)
        data = json.loads(out) if code == 0 and out.strip().startswith("{") else None
        if not isinstance(data, dict):
            raise BridgeError("agent_error", f"codex debug models failed (exit {code}): {clip(err or out, 300)}")
        models = []
        for item in data.get("models") or []:
            if not isinstance(item, dict) or not item.get("slug"):
                continue
            levels = [lv.get("effort") for lv in item.get("supported_reasoning_levels") or [] if isinstance(lv, dict)]
            models.append({
                "id": str(item["slug"]),
                "label": item.get("display_name") or item.get("slug"),
                "context_window": item.get("context_window"),
                "max_context_window": item.get("max_context_window"),
                "note": f"思考强度：{', '.join(str(lv) for lv in levels if lv)}" if levels else None,
            })
        return models

    def sandbox_info(self) -> dict[str, object]:
        return {"available": True, "detail": "Codex built-in Windows sandbox (enforced by Codex): writes limited to the "
                                             "worktree and %TEMP%, no network"}

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            non_interactive=True,
            structured_output=True,
            session_resume=True,
            cancel=True,
            send_message=False,
            verified_on_this_machine=True,
            notes=[
                "headless via `codex exec --json`, prompt on stdin",
                "resume via `codex exec resume <thread_id>`",
                "send_message while running is not supported by exec mode; use resume_task after completion",
            ],
        )

    async def quota_status(self, exe: ResolvedExecutable, timeout: float) -> QuotaInfo | None:
        """``codex app-server`` JSON-RPC ``account/rateLimits/read``: the same numbers as /status in
        the Codex TUI, read from the account, no model call (verified with codex-cli 0.173)."""
        cwd = Path(os.environ.get("TEMP") or Path.home())
        async with JsonRpcClient(exe, ["app-server"], cwd=cwd) as rpc:
            await rpc.request("initialize", {"clientInfo": {"name": "agentbridge", "version": __version__}}, timeout=timeout)
            await rpc.notify("initialized")
            result = await rpc.request("account/rateLimits/read", {}, timeout=timeout)
        return codex_quota(result if isinstance(result, dict) else {})

    async def auth_status(self, exe: ResolvedExecutable, timeout: float) -> tuple[bool | None, str | None]:
        code, out, err = await run_simple(exe, ["login", "status"], timeout=timeout)
        text = (out or err).strip()
        if code == 0:
            return True, text.splitlines()[0][:120] if text else "logged in"
        if "configuration" in text.lower():
            from ..errors import BridgeError

            raise BridgeError(
                "config_error",
                f"{exe.path} cannot load ~/.codex/config.toml (this CLI is probably older than the config; "
                "use the Codex desktop app's bundled CLI or upgrade this one): {text[:300]}",
            )
        if code is None:
            return None, "`codex login status` timed out"
        return False, text[:300] or "not logged in (run `codex login`)"

    async def _recursion_guard_args(self, exe: ResolvedExecutable, cwd=None) -> list[str]:
        if not self.config.options.get("disable_bridge_mcp", True):
            return []
        try:
            # Run in the worker's directory so project-scoped .codex/config.toml servers are listed too.
            code, out, _ = await run_simple(exe, ["mcp", "list", "--json"], cwd=cwd, timeout=20)
            servers = json.loads(out) if code == 0 and out else []
        except Exception as exc:  # noqa: BLE001
            log.warning("codex mcp list failed: %s", exc)
            return []
        guard_names = {n.lower() for n in self.bridge_config.security.recursion_guard_server_names}
        args: list[str] = []
        for server in servers if isinstance(servers, list) else []:
            name = str(server.get("name", ""))
            if not server.get("enabled", True):
                continue
            transport = json.dumps(server.get("transport", {})).lower()
            if name.lower() in guard_names or "agent_bridge" in transport or "agent-bridge" in transport:
                if _SAFE_SERVER_NAME.match(name):
                    args += ["-c", f"mcp_servers.{name}.enabled=false"]
                else:
                    log.warning("cannot disable codex MCP server with unusual name %r", name)
        return args

    async def build_command(self, request: RunRequest, exe: ResolvedExecutable) -> CommandSpec:
        perm = self.permission_args(request.permission_profile)
        if request.resume_session_id:
            args = ["exec", "resume", validate_session_id(request.resume_session_id), "--json"]
        else:
            args = ["exec", "--json", "--color", "never", "-C", str(request.cwd)]
        args += perm
        args += self.tuning_args_for(request)
        args += await self._recursion_guard_args(exe, request.cwd)
        args += list(self.config.extra_args)
        args.append("-")  # read the prompt from stdin
        return CommandSpec(args=args, stdin=request.prompt.encode("utf-8"))

    def new_state(self) -> ParseState:
        state = ParseState()
        state.agent_status = "incomplete"
        return state

    def parse_stdout_line(self, line: str, state: ParseState) -> list[AgentEvent]:
        obj = parse_json_line(line)
        if obj is None:
            return []
        kind = obj.get("type")
        events: list[AgentEvent] = []
        if kind == "thread.started":
            state.session_id = obj.get("thread_id") or state.session_id
        elif kind == "turn.started":
            pass
        elif kind in ("item.started", "item.updated", "item.completed"):
            events += self._item_events(kind, obj.get("item") or {}, state)
        elif kind == "turn.completed":
            state.completed = True
            state.agent_status = "success"
            state.extra["reported"] = "turn.completed"
            state.usage = obj.get("usage")
            events.append(AgentEvent(event_type="agent.usage", payload={"usage": state.usage}))
        elif kind == "turn.failed":
            message = str((obj.get("error") or {}).get("message") or "turn failed")
            if message not in state.errors:
                state.errors.append(message)
            state.agent_status = "error"
            state.extra["reported"] = "turn.failed"
            events.append(AgentEvent(event_type="agent.error", payload={"message": message}))
        elif kind == "error":
            message = str(obj.get("message") or "")
            if message.lower().startswith("reconnecting"):
                state.warnings.append(message)
                events.append(AgentEvent(event_type="agent.warning", payload={"message": message}))
            else:
                if message not in state.errors:
                    state.errors.append(message)
                events.append(AgentEvent(event_type="agent.error", payload={"message": message}))
        else:
            state.unknown_types.add(str(kind))
        return events

    def _item_events(self, phase: str, item: dict[str, Any], state: ParseState) -> list[AgentEvent]:
        itype = item.get("type")
        done = phase == "item.completed"
        if itype == "agent_message":
            if done and item.get("text"):
                state.messages.append(item["text"])
                return [AgentEvent(event_type="agent.message", payload={"text": item["text"]})]
            return []
        if itype == "reasoning":
            return []
        if itype == "command_execution":
            payload = {"tool": "command", "command": item.get("command")}
            if not done:
                return [AgentEvent(event_type="agent.tool_call", payload=payload)] if phase == "item.started" else []
            payload.update(
                exit_code=item.get("exit_code"),
                status=item.get("status"),
                output=clip(item.get("aggregated_output"), 2000),
            )
            return [AgentEvent(event_type="agent.tool_result", payload=payload)]
        if itype == "file_change":
            if not done:
                return []
            return [AgentEvent(event_type="agent.tool_result", payload={"tool": "file_change", "changes": item.get("changes"), "status": item.get("status")})]
        if itype == "mcp_tool_call":
            payload = {"tool": f"mcp:{item.get('server')}/{item.get('tool')}", "status": item.get("status")}
            if phase == "item.started":
                return [AgentEvent(event_type="agent.tool_call", payload=payload)]
            return [AgentEvent(event_type="agent.tool_result", payload=payload)] if done else []
        if itype == "web_search":
            return [AgentEvent(event_type="agent.tool_result", payload={"tool": "web_search", "query": item.get("query")})] if done else []
        if itype == "todo_list":
            return [AgentEvent(event_type="agent.message", payload={"todo": item.get("items")})] if done else []
        if itype == "error":
            message = str(item.get("message") or "")
            state.warnings.append(message)
            return [AgentEvent(event_type="agent.warning", payload={"message": message})] if done else []
        state.unknown_types.add(f"item:{itype}")
        return []

    def finalize(self, state: ParseState, exit_code: int | None) -> RunOutcome:
        if exit_code == 0 and state.agent_status == "incomplete" and not state.errors:
            state.errors.append("codex exited without a turn.completed event")
        outcome = self.outcome_from_state(state, exit_code)
        outcome.agent_reported = state.extra.get("reported")
        if outcome.agent_status == "error" and outcome.failure_kind is None:
            outcome.failure_kind = classify_error_text(outcome.error_message)
        if outcome.agent_status == "error" and outcome.failure_kind == FailureKind.PROCESS_ERROR and state.errors:
            outcome.failure_kind = classify_error_text(" ".join(state.errors))
        return outcome
