"""MOCK integration tests for AgentBridge Manager's web layer (Starlette TestClient).

Real: config file, SQLite, git, worker processes (fake CLI), Job Objects. Not real: agent CLIs.
"""

from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from agent_bridge.adapters.antigravity import AntigravityAdapter
from agent_bridge.adapters.registry import AgentRegistry
from agent_bridge.manager.app import create_app
from agent_bridge.manager.config_store import ConfigStore
from agent_bridge.models import TaskRecord, TaskSpec, TaskStatus, iso, utcnow
from agent_bridge.processes.windows import is_same_process_alive, process_create_time
from agent_bridge.scheduler.manager import TaskManager
from agent_bridge.storage.sqlite import Storage

from ..conftest import git
from .test_scheduler import wait_event, wait_for

BASE = "http://127.0.0.1:8765"
CONFIG = """# test config
[bridge]
max_concurrent_tasks = 3   # comment kept

[agents.fake1]
adapter = "fake_adapter:FakeAdapter"

[agents.fake2]
adapter = "fake_adapter:FakeAdapter"

[agents.kiro]
adapter = "kiro"
executable = "C:/does-not-exist/kiro-cli.exe"

[agents.antigravity]
adapter = "antigravity"
executable = "C:/does-not-exist/agy.exe"
"""


@pytest.fixture
def env(tmp_path: Path, git_repo: Path, monkeypatch):
    monkeypatch.setattr(AntigravityAdapter, "os_sandbox_supported", staticmethod(lambda: False))
    path = tmp_path / "agents.toml"
    path.write_text(CONFIG, encoding="utf-8")
    store = ConfigStore(path, data_dir=str(tmp_path / "data"))
    app, mgr = create_app(store, port=8765)
    client = TestClient(app, base_url=BASE)
    yield SimpleNamespace(store=store, mgr=mgr, client=client, repo=git_repo, tmp=tmp_path, path=path)
    client.close()
    mgr.storage.close()


def post(env, url: str, data: dict | list | None = None, *, origin: str | None = BASE, token: bool = True, **kw):
    items = list(data.items()) if isinstance(data, dict) else list(data or [])
    if token:
        items.append(("_csrf", env.mgr.csrf_token))
    form: dict[str, list[str]] = {}
    for key, value in items:
        form.setdefault(key, []).append(value)
    headers = {"origin": origin} if origin else {}
    headers.update(kw.pop("headers", {}))
    return env.client.post(url, data=form, headers=headers, follow_redirects=False, **kw)


def flash_of(env, response) -> str:
    assert response.status_code == 303, response.text[:500]
    page = env.client.get(response.headers["location"])
    return page.text


def toml(env) -> dict:
    return tomllib.loads(env.path.read_text(encoding="utf-8"))


def bridge_manager(env) -> TaskManager:
    """A TaskManager acting as a running MCP server instance that shares the data dir."""
    config = env.store.config()
    return TaskManager(config, Storage(config.db_path), AgentRegistry(config), supervisor="sup")


# --------------------------------------------------------------------------- web security


def test_foreign_host_header_is_rejected(env) -> None:
    assert env.client.get("/", headers={"host": "evil.example:8765"}).status_code == 400
    assert env.client.get("/").status_code == 200


def test_security_headers(env) -> None:
    r = env.client.get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("kwargs", [
    {"token": False},
    {"origin": "http://evil.example"},
    {"origin": "http://127.0.0.1:9999"},
    {"origin": None},  # neither Origin nor Referer
])
def test_post_requires_same_origin_and_csrf_token(env, kwargs) -> None:
    r = post(env, "/security/default-profile", {"profile": "workspace_write"}, **kwargs)
    assert r.status_code == 403
    assert env.path.read_text(encoding="utf-8") == CONFIG


def test_referer_is_accepted_when_origin_is_missing(env) -> None:
    r = post(env, "/security/default-profile", {"profile": "workspace_write"}, origin=None, headers={"referer": f"{BASE}/security"})
    assert r.status_code == 303
    assert toml(env)["security"]["default_permission_profile"] == "workspace_write"


def test_get_requests_have_no_side_effects(env) -> None:
    for url in ("/", "/agents", "/agents/fake1", "/projects", "/tasks", "/security", "/settings"):
        assert env.client.get(url).status_code == 200, url
    assert env.path.read_text(encoding="utf-8") == CONFIG
    assert env.client.get("/agents/fake1/delete").status_code == 405


def test_invalid_ids_and_unknown_pages(env) -> None:
    assert env.client.get("/tasks/..%5C..%5Cetc").status_code == 404
    assert env.client.get("/tasks/task_20260101000000_zzzzzzzz").status_code == 404
    assert env.client.get("/agents/nobody").status_code == 404
    assert env.client.get("/nope").status_code == 404
    r = post(env, "/agents/Bad%20Id/toggle", {"enabled": "0"})
    assert "无效" in flash_of(env, r)


# --------------------------------------------------------------------------- agents


def test_agent_lifecycle_through_the_ui(env) -> None:
    r = post(env, "/agents", {"agent_id": "fake3", "adapter": "__custom__", "adapter_custom": "fake_adapter:FakeAdapter",
                              "max_concurrent_tasks": "2", "enabled": "on"})
    assert r.headers["location"] == "/agents/fake3"
    assert toml(env)["agents"]["fake3"] == {"enabled": True, "adapter": "fake_adapter:FakeAdapter", "max_concurrent_tasks": 2}
    post(env, "/agents/fake3/toggle", {"enabled": "0"})
    assert toml(env)["agents"]["fake3"]["enabled"] is False
    post(env, "/agents/fake3", {"adapter": "__custom__", "adapter_custom": "fake_adapter:FakeAdapter", "max_concurrent_tasks": "4",
                                "executable": "C:/Python/python.exe", "enabled": "on"})
    assert toml(env)["agents"]["fake3"]["executable"] == "C:/Python/python.exe"
    page = env.client.get("/agents/fake3").text
    assert "fake3" in page and "MOCK test double" in page
    r = post(env, "/agents/fake3/delete")
    assert "没有卸载 CLI" in flash_of(env, r)
    assert "fake3" not in toml(env)["agents"]
    assert "# comment kept" in env.path.read_text(encoding="utf-8")
    assert len(env.store.backups()) == 4


def test_adapter_without_integration_is_explained(env) -> None:
    r = post(env, "/agents", {"agent_id": "newagent", "adapter": "__custom__", "adapter_custom": "not_a_module:Thing"})
    assert "需要先完成 Adapter 接入" in flash_of(env, r)
    assert "newagent" not in toml(env)["agents"]


def test_model_picker_reads_the_cli_catalog_and_accepts_a_custom_name(env) -> None:
    page = env.client.get("/agents/fake1").text
    assert 'id="model-select"' not in page and 'name="model"' in page  # no catalog yet -> free text

    r = post(env, "/agents/fake1/models")
    assert "已读取 2 个模型" in flash_of(env, r)
    page = env.client.get("/agents/fake1").text
    assert 'id="model-select"' in page and "Fake Model A" in page and "窗口 100000" in page
    assert 'id="model-custom-row"' in page

    r = post(env, "/agents/fake1", {"adapter": "fake_adapter:FakeAdapter", "max_concurrent_tasks": "1", "enabled": "on",
                                    "model": "fake-model-b"})
    assert toml(env)["agents"]["fake1"]["model"] == "fake-model-b"

    r = post(env, "/agents/fake1", {"adapter": "fake_adapter:FakeAdapter", "max_concurrent_tasks": "1", "enabled": "on",
                                    "model": "__custom__", "model_custom": "gateway/model-x"})
    assert toml(env)["agents"]["fake1"]["model"] == "gateway/model-x"
    # a name outside the catalog keeps the picker on "自定义" so the value is not silently lost
    assert 'value="__custom__" selected' in env.client.get("/agents/fake1").text


def test_model_picker_reports_a_cli_without_a_catalog(env) -> None:
    r = post(env, "/agents/kiro/models")
    flash = flash_of(env, r)
    assert "读取" in flash and ("失败" in flash or "无法" in flash or "not found" in flash.lower() or "不存在" in flash)


def test_health_check_reports_real_probe_results(env) -> None:
    r = post(env, "/health")
    page = flash_of(env, r)
    assert "健康检查完成" in page
    assert env.mgr.health.results["fake1"]["status"] == "ok"  # python --version
    assert env.mgr.health.results["fake1"]["authenticated"] is None  # no quota-free probe -> unknown
    assert env.mgr.health.results["antigravity"]["status"] == "not_installed"
    overview = env.client.get("/").text
    assert "未安装" in overview and "未知" in overview


def test_agents_page_shows_quota(env) -> None:
    post(env, "/health")
    env.mgr.health.results["fake1"]["quota"] = {
        "supported": True, "source": "test", "exhausted": True, "note": "套餐 plus",
        "windows": [{"label": "5 小时窗口", "remaining_percent": 0.0, "remaining": None, "resets_at": "2026-12-03T06:21:41+00:00"},
                    {"label": "Trial credits", "remaining_percent": 32.8, "remaining": "164 / 500", "resets_at": "2027-01-01"}],
    }
    page = env.client.get("/agents").text
    assert "剩余额度" in page and "额度已用完" in page
    assert "剩余 0%" in page and "剩余 33%" in page and "164 / 500" in page
    assert "2027-01-01 重置" in page and "套餐 plus" in page
    env.mgr.health.results["fake1"]["quota"] = {"supported": False, "windows": [], "note": "没有查询命令"}
    assert "不支持" in env.client.get("/agents").text


# --------------------------------------------------------------------------- security page


def test_unsandboxed_exec_toggle_requires_confirmation_and_is_applied(env) -> None:
    page = env.client.get("/security").text
    assert "当前 Windows 环境不支持 Antigravity 原生命令沙箱" in page
    assert "不可用：派发 restricted_exec 会被拒绝" in page
    r = post(env, "/security/agents/antigravity/option", {"key": "allow_unsandboxed_exec", "value": "1"})
    assert "勾选确认" in flash_of(env, r)
    assert "options" not in toml(env)["agents"]["antigravity"]
    r = post(env, "/security/agents/antigravity/option", {"key": "allow_unsandboxed_exec", "value": "1", "accept_risk": "yes"})
    assert r.status_code == 303
    assert toml(env)["agents"]["antigravity"]["options"]["allow_unsandboxed_exec"] is True
    page = env.client.get("/security").text
    assert "仅 CLI 权限规则（命令白名单），没有操作系统沙箱" in page
    assert "已开启「允许无沙箱执行 restricted_exec」" in env.client.get("/").text
    # a newly started MCP server (fresh registry from the saved file) really uses it
    adapter = AgentRegistry(env.store.config()).get("antigravity").adapter
    assert "--settings" in adapter.permission_args("restricted_exec")
    post(env, "/security/agents/antigravity/option", {"key": "allow_unsandboxed_exec", "value": "0"})
    assert toml(env)["agents"]["antigravity"]["options"]["allow_unsandboxed_exec"] is False
    r = post(env, "/security/agents/fake1/option", {"key": "allow_unsandboxed_exec", "value": "1", "accept_risk": "yes"})
    assert "不是" in flash_of(env, r)


def test_running_instance_on_old_config_is_flagged(env) -> None:
    import os

    storage = env.mgr.storage
    cfg = env.store.config()
    storage.register_instance("inst_live", os.getpid(), process_create_time(os.getpid()), "sup",
                              config_path=str(env.path), config_digest=cfg.config_digest)
    assert "已加载当前配置" in env.client.get("/").text
    post(env, "/security/default-profile", {"profile": "workspace_write"})
    page = env.client.get("/").text
    assert "使用旧配置，需重启" in page and "仍在使用保存前的配置" in page


# --------------------------------------------------------------------------- settings


def test_settings_save_reset_backup_restore(env) -> None:
    r = post(env, "/settings", {"max_concurrent_tasks": "6", "default_timeout_seconds": "1200", "data_dir": "",
                                "worktree_root": str(env.tmp / "wt"), "auto_cleanup": "on", "port": "8899"})
    assert "设置已保存" in flash_of(env, r)
    t = toml(env)
    assert t["bridge"]["max_concurrent_tasks"] == 6 and t["manager"]["port"] == 8899 and t["workspace"]["auto_cleanup"] is True
    r = post(env, "/settings", {"max_concurrent_tasks": "100", "default_timeout_seconds": "1200", "port": "8899"})
    assert "invalid configuration" in flash_of(env, r)
    assert toml(env)["bridge"]["max_concurrent_tasks"] == 6
    post(env, "/settings/reset")
    t = toml(env)
    assert t["bridge"]["max_concurrent_tasks"] == 3 and "root" not in t["workspace"]
    post(env, "/settings/backup")
    names = [b["name"] for b in env.store.backups()]
    original = [n for n in names if (env.tmp / n).read_text(encoding="utf-8") == CONFIG][0]
    post(env, "/settings/restore", {"name": original})
    assert env.path.read_text(encoding="utf-8") == CONFIG
    r = post(env, "/settings/restore", {"name": "..\\..\\secrets.toml"})
    assert "unknown backup" in flash_of(env, r)


def test_invalid_config_still_serves_recovery_page(env) -> None:
    env.store.edit(lambda doc: doc["bridge"].__setitem__("max_queued_tasks", 5))
    env.path.write_text("[bridge]\nsupervisor = 'x'\n", encoding="utf-8")
    page = env.client.get("/agents")
    assert page.status_code == 200 and "配置文件无效" in page.text and "恢复" in page.text


# --------------------------------------------------------------------------- projects


def test_project_add_select_roles_and_prompt(env) -> None:
    r = post(env, "/projects", {"path": str(env.repo)})
    pid = r.headers["location"].rsplit("/", 1)[1]
    assert toml(env)["projects"][pid]["path"] == str(env.repo)
    r = post(env, "/projects", {"path": str(env.repo)})
    assert "已添加为项目" in flash_of(env, r)
    r = post(env, "/projects", {"path": str(env.repo / "src")})
    assert "不是仓库根目录" in flash_of(env, r)
    r = post(env, f"/projects/{pid}", [("supervisor", "kiro"), ("workers", "fake1"), ("workers", "fake2"),
                                        ("default_permission_profile", "workspace_write")])
    assert "Supervisor 已从" in flash_of(env, r)
    p = toml(env)["projects"][pid]
    assert (p["supervisor"], p["workers"], p["default_permission_profile"]) == ("kiro", ["fake1", "fake2"], "workspace_write")
    r = post(env, f"/projects/{pid}", [("supervisor", "fake1"), ("workers", "fake2")])
    assert "MCP Client 注册方式尚未接入" in flash_of(env, r)
    r = post(env, f"/projects/{pid}", [("supervisor", "kiro"), ("workers", "kiro")])
    assert "不能同时" in flash_of(env, r)
    page = env.client.get(f"/projects/{pid}").text
    assert "未注册" in page and "工作区干净" in page
    assert "可派发的 Worker：fake1, fake2" in page and "worker_not_allowed" in page
    assert "不会启动对应的 IDE" in page
    # deleting the agent used by the project is refused
    r = post(env, "/agents/fake1/delete")
    assert "仍被项目使用" in flash_of(env, r)
    r = post(env, f"/projects/{pid}/delete")
    assert "仓库文件没有改动" in flash_of(env, r)
    assert pid not in toml(env).get("projects", {})
    assert env.repo.is_dir()


def test_project_productivity_policy_and_scope(env) -> None:
    r = post(env, "/projects", {"path": str(env.repo)})
    pid = r.headers["location"].rsplit("/", 1)[1]
    url = f"/projects/{pid}"
    fields = [("supervisor", "kiro"), ("workers", "fake1"), ("delegation_policy", "economy")]
    assert post(env, url, fields).status_code == 303
    assert toml(env)["projects"][pid]["delegation_policy"] == "economy"
    assert "查看生产力与历史表现" in env.client.get(url).text
    assert "暂无整单样本" in env.client.get(url + "/productivity").text
    # Existing clients may omit the policy, and invalid choices must not change config.
    post(env, url, [("supervisor", "kiro"), ("workers", "fake1")])
    assert toml(env)["projects"][pid]["delegation_policy"] == "economy"
    before = env.path.read_bytes()
    assert "未知协作策略" in flash_of(env, post(env, url, [("supervisor", "kiro"), ("delegation_policy", "invalid")]))
    assert env.path.read_bytes() == before
    assert post(env, url, fields, token=False).status_code == 403
    for wid, supervisor, repository, task_type in [
        ("visible", "kiro", str(env.repo), "<script>visible</script>"),
        ("other-supervisor", "codex", str(env.repo), "hidden-supervisor"),
        ("other-repo", "kiro", str(env.tmp / "elsewhere"), "hidden-repo"),
    ]:
        env.mgr.storage.record_workflow(repository, supervisor, {
            "workflow_id": wid, "task_ids": [], "task_type": task_type, "mode": "solo",
            "complexity": "small", "result": "accepted", "elapsed_seconds": 10, "attempts": [],
        })
    page = env.client.get(url + "/productivity")
    assert page.status_code == 200
    assert "&lt;script&gt;visible&lt;/script&gt;" in page.text
    assert "<script>visible</script>" not in page.text
    assert "hidden-supervisor" not in page.text and "hidden-repo" not in page.text
    assert "暂无整单样本" in env.client.get(url + "/productivity?task_type=no-match").text
    assert env.path.read_bytes() == before


# --------------------------------------------------------------------------- tasks


async def test_task_pages_escape_worker_content(env) -> None:
    tm = bridge_manager(env)
    await tm.start()
    try:
        out = await tm.dispatch(TaskSpec(
            agent="fake1", title="<script>alert('t')</script>", repository=str(env.repo), permission_profile="workspace_write",
            prompt="<img src=x onerror=alert(1)>\nFAKE:write=evil.html:<script>alert('diff')</script>",
        ))
        await wait_for(tm, out["task_id"])
    finally:
        await tm.shutdown()
        tm.storage.close()
    tid = out["task_id"]
    for url in ("/tasks", f"/tasks/{tid}", f"/tasks/{tid}?tab=logs", f"/tasks/{tid}?tab=logs&source=stdout", f"/tasks/{tid}?tab=diff", "/"):
        text = env.client.get(url).text
        assert "<script>alert" not in text and "<img src=x" not in text, url
    detail = env.client.get(f"/tasks/{tid}").text
    assert "&lt;script&gt;alert(&#39;t&#39;)&lt;/script&gt;" in detail
    assert "Process Outcome" in detail and "pending_supervisor_review" in detail and "evil.html" in detail
    diff = env.client.get(f"/tasks/{tid}?tab=diff").text
    assert "+&lt;script&gt;alert(&#39;diff&#39;)&lt;/script&gt;" in diff
    listing = env.client.get("/tasks?agent=fake1&status=succeeded").text
    assert tid in listing
    assert tid not in env.client.get("/tasks?status=failed").text


async def test_manager_cancels_a_task_owned_by_another_instance(env) -> None:
    tm = bridge_manager(env)
    await tm.start()
    try:
        out = await tm.dispatch(TaskSpec(agent="fake1", title="long", repository=str(env.repo),
                                         prompt="FAKE:spawn_child\nFAKE:sleep=60"))
        child = (await wait_event(tm, out["task_id"], "agent.tool_call"))["payload"]["pid"]
        created = process_create_time(child)
        page = env.client.get(f"/tasks/{out['task_id']}").text
        assert "取消任务" in page and "data-autorefresh" in page
        r = await asyncio.to_thread(post, env, f"/tasks/{out['task_id']}/cancel")
        assert r.status_code == 303
        st = await wait_for(tm, out["task_id"])
        assert st["status"] == "cancelled"
        await asyncio.sleep(0.5)
        assert not is_same_process_alive(child, created), "process tree not terminated"
        for _ in range(100):
            if not tm.running_task_ids():
                break
            await asyncio.sleep(0.1)
        assert tm.storage.get_task(out["task_id"]).status == TaskStatus.CANCELLED  # owner did not overwrite it
    finally:
        await tm.shutdown()
        tm.storage.close()


async def test_cleanup_keeps_unintegrated_work(env) -> None:
    tm = bridge_manager(env)
    await tm.start()
    try:
        out = await tm.dispatch(TaskSpec(agent="fake1", title="w", repository=str(env.repo), permission_profile="workspace_write",
                                         prompt="FAKE:write=new.txt:hello"))
        await wait_for(tm, out["task_id"])
    finally:
        await tm.shutdown()
        tm.storage.close()
    tid, ws = out["task_id"], Path(out["workspace"])
    r = post(env, f"/tasks/{tid}/cleanup")
    assert "未提交的修改" in flash_of(env, r) and ws.is_dir()
    git(ws, "add", "-A")
    git(ws, "commit", "-q", "-m", "worker result")
    r = post(env, f"/tasks/{tid}/cleanup", {"delete_branch": "on"})
    assert "尚未合并" in flash_of(env, r) and ws.is_dir()
    r = post(env, f"/tasks/{tid}/cleanup")
    assert "清理完成" in flash_of(env, r)
    assert not ws.exists()
    assert git(env.repo, "branch", "--list", out["branch"]).strip(), "branch with the worker's commit must be kept"


def test_manager_never_recovers_or_removes_other_instances_tasks(env) -> None:
    storage: Storage = env.mgr.storage
    storage.register_instance("inst_dead", 999_999, 1.0, "codex")
    now = iso(utcnow()) or ""
    storage.insert_task(TaskRecord(task_id="task_20260101000000_deadbeef", agent="fake1", title="orphan", prompt="p",
                                   status=TaskStatus.RUNNING, permission_profile="read_only", workspace_mode="shared",
                                   repository=str(env.repo), base_ref="HEAD", timeout_seconds=60, owner_instance="inst_dead",
                                   created_at=now, updated_at=now, started_at=now))
    for url in ("/", "/tasks", "/tasks/task_20260101000000_deadbeef", "/security"):
        assert env.client.get(url).status_code == 200
    post(env, "/health")
    assert storage.get_task("task_20260101000000_deadbeef").status == TaskStatus.RUNNING
    assert any(i["instance_id"] == "inst_dead" for i in storage.list_instances())
    assert "运行中任务" in env.client.get("/").text


def test_redirect_without_back_field_never_targets_the_post_url(env) -> None:
    r = post(env, "/health")
    assert r.headers["location"] == "/"
    r = post(env, "/health", headers={"referer": f"{BASE}/agents?x=1"})
    assert r.headers["location"] == "/agents?x=1"
    r = post(env, "/health", {"_back": "//evil.example/"})
    assert r.headers["location"] == "/"


def test_flash_is_shown_once(env) -> None:
    r = post(env, "/settings/backup")
    first = env.client.get(r.headers["location"])
    assert "已备份到" in first.text
    second = env.client.get("/settings")
    assert "已备份到" not in second.text


def test_cli_build_store_uses_server_resolution(tmp_path: Path, monkeypatch) -> None:
    from agent_bridge.manager.cli import build_store

    cfg = tmp_path / "a.toml"
    cfg.write_text(f"[bridge]\ndata_dir = '{(tmp_path / 'dd').as_posix()}'\n[manager]\nport = 9100\n", encoding="utf-8")
    monkeypatch.delenv("AGENT_BRIDGE_DATA_DIR", raising=False)
    store, parsed = build_store(str(cfg), None)
    assert store.path == cfg.resolve() and Path(store.data_dir) == (tmp_path / "dd").resolve()
    assert parsed is not None and parsed.manager.port == 9100
    store2, _ = build_store(str(cfg), str(tmp_path / "cli"))
    assert Path(store2.data_dir) == (tmp_path / "cli").resolve()
