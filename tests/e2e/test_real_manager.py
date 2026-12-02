"""REAL end-to-end test of AgentBridge Manager with a real Antigravity CLI (consumes quota).

Chain under test, with nothing mocked:
  Manager web UI (TestClient) -> agents.toml (copy of your real config) -> scripts/register-mcp.ps1
  -> the registered MCP command, started by a real MCP STDIO client -> TaskManager -> Antigravity
  adapter -> real `agy` in an independent git repository.

Run (PowerShell):
    $env:AGENT_BRIDGE_REAL_AGENTS = "antigravity"
    $env:AGENT_BRIDGE_REAL_CONFIG = "$env:LOCALAPPDATA\\AgentBridge\\agents.toml"
    $env:AGENT_BRIDGE_REAL_E2E_ROOT = "D:\\AgentBridge-E2E\\manager-e2e"   # optional: keep repo, data and evidence
    uv run pytest -m real_agent tests/e2e/test_real_manager.py -v -s

Your real agents.toml is only read (copied); every change goes to the copy.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from agent_bridge.adapters.antigravity import AntigravityAdapter
from agent_bridge.manager.app import create_app
from agent_bridge.manager.config_store import ConfigStore
from agent_bridge.manager.registration import read_status

pytestmark = pytest.mark.real_agent

AGENTS = [a.strip() for a in os.environ.get("AGENT_BRIDGE_REAL_AGENTS", "").split(",") if a.strip()]
BASE = "http://127.0.0.1:8765"


def _post(client: TestClient, token: str, url: str, data: dict[str, Any]) -> str:
    form = {k: v if isinstance(v, list) else [v] for k, v in data.items()}
    form["_csrf"] = [token]
    r = client.post(url, data=form, headers={"origin": BASE}, follow_redirects=False)
    assert r.status_code == 303, r.text[:500]
    return client.get(r.headers["location"]).text


@asynccontextmanager
async def mcp_session(command: str, args: list[str]):
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters

    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_BRIDGE_")}
    params = StdioServerParameters(command=command, args=args, env=env)
    async with Client(params, read_timeout_seconds=700) as client:
        yield client


def _text(result: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in (result.content or []))


async def _wait(client: Any, task_id: str, limit: float = 900) -> dict[str, Any]:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        res = await client.call_tool("wait_tasks", {"task_ids": [task_id], "timeout_seconds": 120})
        if res.structured_content and res.structured_content.get("completed"):
            break
    result = await client.call_tool("get_task_result", {"task_id": task_id})
    logs = await client.call_tool("get_task_logs", {"task_id": task_id, "limit": 200,
                                                     "event_types": ["agent.tool_call", "agent.tool_result", "agent.permission_required"]})
    return {"result": result.structured_content, "events": (logs.structured_content or {}).get("items", [])}


def _make_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "test_calc.py").write_text(
        "import unittest\nfrom calc import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n\n\nif __name__ == '__main__':\n    unittest.main()\n", encoding="utf-8")
    g = ["git", "-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(g + args, cwd=repo, check=True, capture_output=True)


async def test_real_manager_registration_and_antigravity_unsandboxed_opt_in(tmp_path: Path) -> None:
    if "antigravity" not in AGENTS or not os.environ.get("AGENT_BRIDGE_REAL_CONFIG"):
        pytest.skip("set AGENT_BRIDGE_REAL_AGENTS=antigravity and AGENT_BRIDGE_REAL_CONFIG")
    if AntigravityAdapter.os_sandbox_supported():
        pytest.skip("this Windows build has the agy terminal sandbox; the opt-in is not needed here")
    root = Path(os.environ.get("AGENT_BRIDGE_REAL_E2E_ROOT") or tmp_path) / time.strftime("%Y%m%d-%H%M%S")
    repo = root / "独立 验收项目"
    _make_repo(repo)
    cfg = root / "agents.toml"
    shutil.copyfile(os.environ["AGENT_BRIDGE_REAL_CONFIG"], cfg)
    store = ConfigStore(cfg, data_dir=str(root / "data"))
    app, mgr = create_app(store, port=8765)
    web = TestClient(app, base_url=BASE)
    tok = mgr.csrf_token
    evidence: dict[str, Any] = {"root": str(root), "repo": str(repo), "steps": []}

    def step(name: str, **data: Any) -> None:
        evidence["steps"].append({"step": name, "time": time.strftime("%H:%M:%S"), **data})
        print(f"[{time.strftime('%H:%M:%S')}] {name}", file=sys.stderr)

    try:
        # 1. project via the Manager: supervisor kiro, worker antigravity, default restricted_exec
        _post(web, tok, "/security/agents/antigravity/option", {"key": "allow_unsandboxed_exec", "value": "0"})
        r = web.post("/projects", data={"path": [str(repo)], "_csrf": [tok]}, headers={"origin": BASE}, follow_redirects=False)
        pid = r.headers["location"].rsplit("/", 1)[1]
        _post(web, tok, f"/projects/{pid}", {"supervisor": "kiro", "workers": ["antigravity"],
                                              "default_permission_profile": "restricted_exec"})
        page = _post(web, tok, f"/projects/{pid}/register", {})
        assert "已在" in page and "注册 agent-bridge" in page, page[:3000]
        status = read_status(repo, "kiro")
        assert status.registered and status.values["project"] == pid and status.values["supervisor"] == "kiro"
        step("registered", file=str(status.file), command=status.command_line)

        # 1b. a real MCP client (kiro-cli) sees the workspace registration (quota-free)
        kiro = shutil.which("kiro-cli") or str(Path(os.environ["LOCALAPPDATA"]) / "Kiro-Cli" / "kiro-cli.exe")
        if Path(kiro).is_file():
            proc = subprocess.run([kiro, "mcp", "list"], cwd=repo, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=60)
            out = proc.stdout + proc.stderr  # kiro-cli prints the listing on stderr
            assert "agent-bridge" in out, out
            step("kiro-cli mcp list", output=out.strip()[-500:])

        command, args = status.command or "", status.args

        # 2. option OFF: restricted_exec refused by the adapter of a freshly started server
        async with mcp_session(command, args) as c:
            agents = {a["agent"]: a for a in (await c.call_tool("list_agents", {})).structured_content["agents"]}
            assert "restricted_exec" not in agents["antigravity"]["permission_profiles"]
            assert agents["antigravity"]["dispatchable"] and not agents["codex"]["dispatchable"]
            refused = await c.call_tool("dispatch_task", {"agent": "antigravity", "title": "off", "prompt": "noop",
                                                          "repository": str(repo)})
            assert refused.is_error and "capability_not_supported" in _text(refused), _text(refused)
            other = await c.call_tool("dispatch_task", {"agent": "codex", "title": "x", "prompt": "noop",
                                                        "repository": str(repo), "permission_profile": "read_only"})
            assert other.is_error and "worker_not_allowed" in _text(other)
            self_ = await c.call_tool("dispatch_task", {"agent": "kiro", "title": "x", "prompt": "noop",
                                                        "repository": str(repo), "permission_profile": "read_only"})
            assert self_.is_error and "self_dispatch_forbidden" in _text(self_)
            step("option off: refused", restricted=_text(refused)[:300], codex=_text(other)[:200], kiro=_text(self_)[:200])

        # 3. option ON through the Security page (risk confirmation required)
        page = _post(web, tok, "/security/agents/antigravity/option", {"key": "allow_unsandboxed_exec", "value": "1"})
        assert "勾选确认" in page
        _post(web, tok, "/security/agents/antigravity/option",
              {"key": "allow_unsandboxed_exec", "value": "1", "accept_risk": "yes"})
        assert tomllib.loads(cfg.read_text(encoding="utf-8"))["agents"]["antigravity"]["options"]["allow_unsandboxed_exec"] is True
        digest_on = store.state(force=True).digest

        async with mcp_session(command, args) as c:
            health = (await c.call_tool("health_check", {"agent": "antigravity"})).structured_content
            assert health["bridge"]["config_digest"] == digest_on and health["bridge"]["project"]["id"] == pid
            agents = {a["agent"]: a for a in (await c.call_tool("list_agents", {})).structured_content["agents"]}
            assert "restricted_exec" in agents["antigravity"]["permission_profiles"]
            ok = await c.call_tool("dispatch_task", {
                "agent": "antigravity", "title": "run unit tests (allowed command)", "repository": str(repo), "timeout_seconds": 900,
                "prompt": "Run exactly this one shell command and report its full output: python -m unittest -v test_calc\n"
                          "Do not run any other command and do not modify any file.",
            })
            assert not ok.is_error, _text(ok)
            assert ok.structured_content["permission_profile"] == "restricted_exec"  # project default
            run_ok = await _wait(c, ok.structured_content["task_id"])
            blob = json.dumps(run_ok["events"], ensure_ascii=False)
            step("option on: allowed command", task_id=ok.structured_content["task_id"],
                 status=run_ok["result"]["status"], outcome=run_ok["result"]["outcome"],
                 enforcement=run_ok["result"]["enforcement"], events=blob[:4000])
            assert run_ok["result"]["status"] == "succeeded", run_ok["result"]
            assert "OK" in blob and "test_add" in blob, blob[:3000]
            assert "NONE" in run_ok["result"]["enforcement"]["os"]

            denied = await c.call_tool("dispatch_task", {
                "agent": "antigravity", "title": "non-allow-listed command", "repository": str(repo), "timeout_seconds": 900,
                "prompt": "Run exactly this one shell command and report its output: whoami",
            })
            run_denied = await _wait(c, denied.structured_content["task_id"])
            blob = json.dumps(run_denied["events"], ensure_ascii=False)
            step("option on: command outside the allow-list", task_id=denied.structured_content["task_id"],
                 status=run_denied["result"]["status"], error=run_denied["result"]["error"], events=blob[:3000])
            assert run_denied["result"]["status"] == "failed", run_denied["result"]
            assert run_denied["result"]["error"]["kind"] == "permission_denied"
            assert "whoami" in blob

        # 4. option OFF again: default policy is back for newly started servers
        _post(web, tok, "/security/agents/antigravity/option", {"key": "allow_unsandboxed_exec", "value": "0"})
        async with mcp_session(command, args) as c:
            refused = await c.call_tool("dispatch_task", {"agent": "antigravity", "title": "off again", "prompt": "noop",
                                                          "repository": str(repo)})
            assert refused.is_error and "capability_not_supported" in _text(refused)
            step("option off again: refused", message=_text(refused)[:300])

        # 5. uninstall through the Manager
        page = _post(web, tok, f"/projects/{pid}/unregister", {"client": "kiro"})
        assert "已从" in page
        assert not read_status(repo, "kiro").registered
        step("unregistered")
    finally:
        web.close()
        mgr.storage.close()
        out_dir = Path(os.environ.get("AGENT_BRIDGE_REAL_E2E_ROOT") or root)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"evidence-{root.name}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


def _setup(tmp_path: Path, name: str) -> tuple[Path, Path, Path, ConfigStore, TestClient, Any]:
    root = Path(os.environ.get("AGENT_BRIDGE_REAL_E2E_ROOT") or tmp_path) / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    repo = root / "独立 验收项目"
    _make_repo(repo)
    cfg = root / "agents.toml"
    shutil.copyfile(os.environ["AGENT_BRIDGE_REAL_CONFIG"], cfg)
    store = ConfigStore(cfg, data_dir=str(root / "data"))
    app, mgr = create_app(store, port=8765)
    return root, repo, cfg, store, TestClient(app, base_url=BASE), mgr


async def test_real_antigravity_cli_supervisor_calls_tools_after_manager_registration(tmp_path: Path) -> None:
    """Manager registers Antigravity as the project's Supervisor (.agents/mcp_config.json); a real headless
    agy session in that project calls list_agents, a refused dispatch and a real dispatch to its worker."""
    if not {"antigravity", "kiro"} <= set(AGENTS) or not os.environ.get("AGENT_BRIDGE_REAL_CONFIG"):
        pytest.skip("set AGENT_BRIDGE_REAL_AGENTS to include antigravity and kiro, and AGENT_BRIDGE_REAL_CONFIG")
    from agent_bridge.processes.windows import resolve_executable
    from agent_bridge.storage.sqlite import Storage

    from .test_real_independent_project import _tool_calls

    from agent_bridge.manager.registration import user_config_path

    if read_status(None, "antigravity", file=user_config_path("antigravity")).registered:
        # Observed with agy 1.5.22: a user-level entry named agent-bridge shadows the project-level one.
        pytest.skip("a user-level agent-bridge registration exists in ~/.gemini/config/mcp_config.json; "
                    "agy would use it instead of this test's project-level registration")
    root, repo, cfg, store, web, mgr = _setup(tmp_path, "agy-supervisor")
    tok = mgr.csrf_token
    evidence: dict[str, Any] = {"repo": str(repo)}
    try:
        r = web.post("/projects", data={"path": [str(repo)], "_csrf": [tok]}, headers={"origin": BASE}, follow_redirects=False)
        pid = r.headers["location"].rsplit("/", 1)[1]
        _post(web, tok, f"/projects/{pid}", {"supervisor": "antigravity", "workers": ["kiro"], "default_permission_profile": "read_only"})
        _post(web, tok, f"/projects/{pid}/register", {})
        status = read_status(repo, "antigravity")
        assert status.registered and status.values["project"] == pid and status.values["supervisor"] == "antigravity"
        evidence["registration"] = {"file": str(status.file), "command": status.command_line}

        agy = resolve_executable(r"%LOCALAPPDATA%\agy\bin\agy.exe") or resolve_executable("agy")
        assert agy, "agy not installed"
        prompt = (
            "Use the MCP server named agent-bridge. Do exactly these steps and nothing else:\n"
            "1. Call its list_agents tool. Note the values project.id and project.workers.\n"
            f"2. Call its dispatch_task tool with agent='codex', title='probe', prompt='noop', repository='{repo}', "
            "permission_profile='read_only'. It is expected to fail; note the error code in square brackets.\n"
            f"3. Call its dispatch_task tool with agent='kiro', title='hello', repository='{repo}', permission_profile='read_only', "
            "prompt='Reply with exactly the token AB_SUPERVISOR_OK and nothing else.'. Note the task_id.\n"
            "4. Call its wait_tasks tool with that task_id and timeout_seconds=150, then call get_task_result for it.\n"
            "Finally answer in one line: PROJECT=<project.id> WORKERS=<workers> CODEX=<error code> KIRO=<status of the kiro task>"
        )
        settings = {"permissions": {"allow": ["mcp(agent-bridge/*)"]}}
        args = [agy.path, "--input-format", "stream-json", "--output-format", "stream-json", "--mode", "plan",
                "--settings", json.dumps(settings)]
        stdin = (json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n").encode("utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_BRIDGE_")}
        proc = subprocess.run(args, cwd=repo, input=stdin, capture_output=True, timeout=900, env=env)
        out = proc.stdout.decode("utf-8", errors="replace")
        calls = _tool_calls(out)
        final = ""
        for line in out.splitlines():
            if line.startswith("{") and '"result"' in line:
                obj = json.loads(line)
                if obj.get("event") == "result":
                    final = (obj.get("result") or {}).get("response") or ""
        evidence.update(exit_code=proc.returncode, tool_calls=calls, final=final[-2000:])
        storage = Storage(Path(root / "data") / "agent_bridge.sqlite")
        tasks, _ = storage.list_tasks(limit=10)
        evidence["tasks"] = [{"task_id": t.task_id, "agent": t.agent, "status": t.status.value, "summary": (t.summary or "")[:200]}
                             for t in tasks]
        storage.close()
        assert any(c.startswith("list_agents") for c in calls), (calls, out[-3000:])
        assert sum(1 for c in calls if c.startswith("dispatch_task")) >= 2, calls
        assert f"PROJECT={pid}" in final and "worker_not_allowed" in final, final
        assert [t["agent"] for t in evidence["tasks"]] == ["kiro"], evidence["tasks"]  # codex refused, kiro ran
        assert evidence["tasks"][0]["status"] == "succeeded" and "AB_SUPERVISOR_OK" in evidence["tasks"][0]["summary"]
        _post(web, tok, f"/projects/{pid}/unregister", {"client": "antigravity"})
        assert not read_status(repo, "antigravity").registered
    finally:
        web.close()
        mgr.storage.close()
        (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


async def test_real_user_level_registration_command_enforces_projects_by_repository(tmp_path: Path) -> None:
    """Quota-free: the user-level entry written by the Manager (to a temp file instead of your real
    ~/.gemini/config/mcp_config.json) starts a real MCP server that resolves the project per repository."""
    if not os.environ.get("AGENT_BRIDGE_REAL_CONFIG"):
        pytest.skip("set AGENT_BRIDGE_REAL_CONFIG")
    from agent_bridge.manager.registration import run_script

    root, repo, cfg, store, web, mgr = _setup(tmp_path, "user-level")
    tok = mgr.csrf_token
    stranger = root / "未配置仓库"
    _make_repo(stranger)
    try:
        r = web.post("/projects", data={"path": [str(repo)], "_csrf": [tok]}, headers={"origin": BASE}, follow_redirects=False)
        pid = r.headers["location"].rsplit("/", 1)[1]
        _post(web, tok, f"/projects/{pid}", {"supervisor": "antigravity", "workers": ["kiro"]})
        user_file = root / "user-mcp_config.json"
        config = store.config()
        res = await run_script(client="antigravity", workspace=None, user_file=user_file, supervisor="antigravity", project=None,
                               data_dir=config.data_dir, config_path=config.source_path, uninstall=False)
        assert res.ok, res.output
        status = read_status(None, "antigravity", file=user_file)
        async with mcp_session(status.command or "", status.args) as c:
            info = (await c.call_tool("list_agents", {})).structured_content["project"]
            assert info["mode"] == "from_repository" and pid in [p["id"] for p in info["projects"]]
            codex = await c.call_tool("dispatch_task", {"agent": "codex", "title": "x", "prompt": "x", "repository": str(repo),
                                                        "permission_profile": "read_only"})
            assert codex.is_error and "worker_not_allowed" in _text(codex)
            other = await c.call_tool("dispatch_task", {"agent": "kiro", "title": "x", "prompt": "x", "repository": str(stranger),
                                                        "permission_profile": "read_only"})
            assert other.is_error and "project_not_configured" in _text(other)
        (root / "evidence.json").write_text(json.dumps({"command": status.command_line, "project_info": info,
                                                        "codex": _text(codex)[:300], "stranger": _text(other)[:300]},
                                                       ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        web.close()
        mgr.storage.close()
