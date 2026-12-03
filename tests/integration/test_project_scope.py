"""MOCK integration tests: --project constraints enforced by the real TaskManager (fake worker CLI),
instance registration of the config digest, and the database migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agent_bridge.config import AgentConfig, ProjectConfig
from agent_bridge.errors import BridgeError
from agent_bridge.models import TaskSpec
from agent_bridge.storage.sqlite import Storage

from ..conftest import fake_config, make_manager
from .test_scheduler import wait_for


def project_config(tmp_path: Path, repo: Path, **project_kw):
    config = fake_config(tmp_path, fake3=AgentConfig(adapter="fake_adapter:FakeAdapter"))
    kw = {"path": str(repo), "supervisor": "sup", "workers": ["fake1", "fake2"]}
    kw.update(project_kw)
    config.projects = {"demo": ProjectConfig(**kw)}
    config.source_path = str(tmp_path / "agents.toml")
    config.config_digest = "abc123"
    return config


def spec(repo: Path, agent: str, **kw) -> TaskSpec:
    return TaskSpec(agent=agent, title="t", prompt="FAKE:sleep=0", repository=str(repo), **kw)


async def test_project_workers_and_default_profile_are_enforced(tmp_path: Path, git_repo: Path) -> None:
    config = project_config(tmp_path, git_repo, default_permission_profile="workspace_write", delegation_policy="solo")
    mgr = make_manager(config)
    mgr.project_id, mgr.project = "demo", config.projects["demo"]
    await mgr.start()
    try:
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(spec(git_repo, "fake3"))
        assert err.value.code == "worker_not_allowed"
        out = await mgr.dispatch(spec(git_repo, "fake1"))
        assert out["permission_profile"] == "workspace_write"  # project default, global default is read_only
        explicit = await mgr.dispatch(spec(git_repo, "fake2", permission_profile="read_only"))
        assert explicit["permission_profile"] == "read_only"
        await wait_for(mgr, out["task_id"])
        await wait_for(mgr, explicit["task_id"])
        # resume and retry go through the same guard
        assert (await mgr.retry(out["task_id"]))["agent"] == "fake1"
        agents = {a["agent"]: a for a in mgr.list_agents()["agents"]}
        assert agents["fake1"]["dispatchable"] and not agents["fake3"]["dispatchable"]
        assert agents["fake3"]["project_worker"] is False
        listing = mgr.list_agents()
        assert listing["project"]["workers"] == ["fake1", "fake2"] and listing["default_permission_profile"] == "workspace_write"
        assert listing["project"]["delegation_policy"]["mode"] == "solo"
        assert listing["project"]["delegation_policy"]["enforcement"] == "advisory_only"
        assert (await mgr.get_productivity_summary(str(git_repo), None, 100))["policy"]["mode"] == "solo"
        health = await mgr.health(None)
        assert health["bridge"]["project"]["id"] == "demo" and health["bridge"]["config_digest"] == "abc123"
        inst = [i for i in mgr.storage.list_instances() if i["instance_id"] == mgr.instance_id][0]
        assert (inst["project"], inst["config_digest"], inst["config_path"]) == ("demo", "abc123", config.source_path)
    finally:
        await mgr.shutdown()
        mgr.storage.close()


async def test_unconfigured_project_and_supervisor_mismatch_refuse_everything(tmp_path: Path, git_repo: Path) -> None:
    config = project_config(tmp_path, git_repo, supervisor="other")
    mgr = make_manager(config, supervisor="sup")
    mgr.project_id, mgr.project = "demo", config.projects["demo"]
    with pytest.raises(BridgeError) as err:
        await mgr.dispatch(spec(git_repo, "fake1"))
    assert err.value.code == "supervisor_mismatch"
    assert any("expects supervisor" in w for w in mgr.project_warnings())

    mgr.project_id, mgr.project = "missing", None
    with pytest.raises(BridgeError) as err:
        await mgr.dispatch(spec(git_repo, "fake1"))
    assert err.value.code == "project_not_configured"
    assert not any(a["dispatchable"] for a in mgr.list_agents()["agents"])
    mgr.storage.close()


async def test_without_project_behaviour_is_unchanged(tmp_path: Path, git_repo: Path) -> None:
    config = project_config(tmp_path, git_repo)
    mgr = make_manager(config)
    assert mgr.project_id is None
    out = await mgr.dispatch(spec(git_repo, "fake3"))
    assert out["permission_profile"] == "read_only"
    await wait_for(mgr, out["task_id"])
    assert "project" not in mgr.list_agents()
    mgr.storage.close()


async def test_project_from_repository_mode_for_user_level_registrations(tmp_path: Path, git_repo: Path) -> None:
    from ..conftest import git

    other_repo = tmp_path / "other"
    other_repo.mkdir()
    (other_repo / "f.txt").write_text("x", encoding="utf-8")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "i")):
        git(other_repo, *args)
    stranger = tmp_path / "stranger"
    stranger.mkdir()
    git(stranger, "init", "-q", "-b", "main")
    config = fake_config(tmp_path, fake3=AgentConfig(adapter="fake_adapter:FakeAdapter"))
    config.projects = {
        "mine": ProjectConfig(path=str(git_repo), supervisor="sup", workers=["fake1"], default_permission_profile="workspace_write", delegation_policy="speed"),
        "theirs": ProjectConfig(path=str(other_repo), supervisor="codex", workers=["fake1"]),
        "unset": ProjectConfig(path=str(stranger), workers=["fake1"]),
    }
    mgr = make_manager(config)
    mgr.project_from_repository = True
    await mgr.start()
    try:
        out = await mgr.dispatch(spec(git_repo / "src", "fake1"))  # a subfolder of the same repository counts
        assert out["permission_profile"] == "workspace_write"
        # ...but a separate repository nested inside the project does not inherit its workers
        nested = git_repo / "vendor" / "lib"
        nested.mkdir(parents=True)
        (nested / "x.txt").write_text("x", encoding="utf-8")
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "i")):
            git(nested, *args)
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(spec(nested, "fake1"))
        assert err.value.code == "project_not_configured"
        # a .git FILE pointing at another repository is refused the same way
        gitfile = git_repo / "docs"
        gitfile.mkdir()
        (gitfile / ".git").write_text(f"gitdir: {other_repo / '.git'}\n", encoding="utf-8")
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(spec(gitfile, "fake1"))
        assert err.value.code in ("project_not_configured", "workspace_error")
        agents = {a["agent"]: a for a in mgr.list_agents()["agents"]}
        assert agents["fake1"]["dispatchable"] and not agents["fake2"]["dispatchable"]
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(spec(git_repo, "fake2"))
        assert err.value.code == "worker_not_allowed"
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(spec(other_repo, "fake1"))
        assert err.value.code == "supervisor_mismatch"
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(spec(stranger, "fake1"))
        assert err.value.code == "supervisor_mismatch"  # a user-level server needs an explicit supervisor
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(spec(tmp_path, "fake1"))
        assert err.value.code in ("project_not_configured", "invalid_repository")
        await wait_for(mgr, out["task_id"])
        info = mgr.list_agents()["project"]
        assert info["mode"] == "from_repository" and [p["id"] for p in info["projects"]] == ["mine"]
        assert info["projects"][0]["delegation_policy"]["mode"] == "speed"
        assert (await mgr.get_productivity_summary(str(git_repo), None, 100))["policy"]["mode"] == "speed"
        with pytest.raises(BridgeError):
            await mgr.get_productivity_summary(str(other_repo), None, 100)
        inst = [i for i in mgr.storage.list_instances() if i["instance_id"] == mgr.instance_id][0]
        assert inst["project"] == "@repository"
        # the worker is removed from the project; a restarted server refuses retry/resume
        config.projects["mine"] = ProjectConfig(path=str(git_repo), supervisor="sup", workers=["fake3"])
        for call in (lambda: mgr.retry(out["task_id"]), lambda: mgr.resume(out["task_id"], "x", None)):
            with pytest.raises(BridgeError) as err:
                await call()
            assert err.value.code == "worker_not_allowed"
    finally:
        await mgr.shutdown()
        mgr.storage.close()


async def test_project_not_configured_repository_is_refused(tmp_path: Path, git_repo: Path) -> None:
    config = fake_config(tmp_path)
    config.projects = {}
    mgr = make_manager(config)
    mgr.project_from_repository = True
    with pytest.raises(BridgeError) as err:
        await mgr.dispatch(spec(git_repo, "fake1"))
    assert err.value.code == "project_not_configured" and "AgentBridge Manager" in err.value.message
    assert any("no project" in w for w in mgr.project_warnings())
    mgr.storage.close()


def test_project_and_from_repository_are_exclusive(tmp_path: Path) -> None:
    from agent_bridge.adapters.registry import AgentRegistry
    from agent_bridge.scheduler.manager import TaskManager

    config = fake_config(tmp_path)
    with pytest.raises(BridgeError):
        TaskManager(config, Storage(config.db_path), AgentRegistry(config), supervisor="s", project="p", project_from_repository=True)
    from agent_bridge.server import main

    with pytest.raises(SystemExit):
        main(["--project", "p", "--project-from-repository", "doctor"])


def test_server_constructs_task_manager_with_project(tmp_path: Path, git_repo: Path) -> None:
    from agent_bridge.server import App

    config = project_config(tmp_path, git_repo)
    app = App(config, "sup", "demo")
    assert app.manager.project_id == "demo" and app.manager.project is config.projects["demo"]
    app.storage.close()


def test_invalid_project_argument_exits(monkeypatch) -> None:
    from agent_bridge.server import main

    with pytest.raises(SystemExit) as exc:
        main(["--project", "Bad Id", "doctor"])
    assert exc.value.code == 2


def test_v2_database_is_migrated(tmp_path: Path) -> None:
    db = tmp_path / "old.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE instances (instance_id TEXT PRIMARY KEY, pid INTEGER NOT NULL, pid_created REAL,
                                supervisor TEXT, started_at TEXT NOT NULL);
        INSERT INTO instances VALUES ('inst_old', 1, 1.0, 'codex', '2026-01-01T00:00:00+00:00');
    """)
    conn.close()
    storage = Storage(db)
    rows = storage.list_instances()
    assert rows[0]["instance_id"] == "inst_old" and rows[0]["config_digest"] is None
    storage.register_instance("inst_new", 2, None, "kiro", project="p", config_path="c", config_digest="d")
    assert {r["instance_id"]: r["project"] for r in storage.list_instances()} == {"inst_old": None, "inst_new": "p"}
    storage.close()
    Storage(db).close()  # second open: migration is idempotent
