"""MOCK tests: Antigravity's allow_unsandboxed_exec gate cannot be bypassed by hand-written
permission_args / extra_args, and describe_enforcement matches the actual behaviour."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bridge.adapters.antigravity import AntigravityAdapter, grants_commands
from agent_bridge.config import AgentConfig, BridgeConfig
from agent_bridge.errors import BridgeError

ALLOW = json.dumps({"permissions": {"allow": ["command(regex:.*)"]}})


def adapter(monkeypatch, *, sandbox: bool, opt_in: bool, **cfg) -> AntigravityAdapter:
    monkeypatch.setattr(AntigravityAdapter, "os_sandbox_supported", staticmethod(lambda: sandbox))
    options = dict(cfg.pop("options", {}))
    options["allow_unsandboxed_exec"] = opt_in
    agent = AgentConfig(adapter="antigravity", options=options, **cfg)
    return AntigravityAdapter("agy", agent, BridgeConfig())


@pytest.mark.parametrize("cfg", [
    {},                                                                    # built-in mapping
    {"permission_args": {"restricted_exec": ["--mode", "accept-edits"]}},  # hand-written args, no allow rules
    {"permission_args": {"restricted_exec": ["--mode", "accept-edits", "--settings", ALLOW]}},
])
def test_restricted_exec_refused_without_sandbox_and_opt_in(monkeypatch, cfg) -> None:
    a = adapter(monkeypatch, sandbox=False, opt_in=False, **cfg)
    with pytest.raises(BridgeError) as err:
        a.permission_args("restricted_exec")
    assert err.value.code == "capability_not_supported"
    assert a.describe_enforcement("restricted_exec")["os"].startswith("refused")


@pytest.mark.parametrize("cfg, profile", [
    ({"permission_args": {"custom": ["--mode", "accept-edits", "--settings", ALLOW]}}, "custom"),
    ({"permission_args": {"workspace_write": ["--mode", "accept-edits", "--settings", ALLOW]}}, "workspace_write"),
    ({"permission_args": {"custom": ["--mode", "always-proceed"]}}, "custom"),
    ({"extra_args": ["--settings", ALLOW]}, "read_only"),
    ({"extra_args": ["--settings=" + ALLOW]}, "workspace_write"),
])
def test_other_profiles_that_grant_commands_are_refused(monkeypatch, cfg, profile) -> None:
    a = adapter(monkeypatch, sandbox=False, opt_in=False, **cfg)
    with pytest.raises(BridgeError) as err:
        a.permission_args(profile)
    assert err.value.code == "capability_not_supported"


def test_settings_file_is_inspected_and_unreadable_file_fails_closed(monkeypatch, tmp_path: Path) -> None:
    good = tmp_path / "edits-only.json"
    good.write_text(json.dumps({"permissions": {"allow": ["read_file(*)"]}}), encoding="utf-8")
    bad = tmp_path / "commands.json"
    bad.write_text(ALLOW, encoding="utf-8")
    assert not grants_commands(["--settings", str(good)])
    assert grants_commands(["--settings", str(bad)])
    assert grants_commands(["--settings", str(tmp_path / "missing.json")])
    ok = adapter(monkeypatch, sandbox=False, opt_in=False, permission_args={"custom": ["--mode", "plan", "--settings", str(good)]})
    assert ok.permission_args("custom")[-1] == str(good)


def test_escaped_json_relative_paths_and_bad_json_fail_closed(monkeypatch, tmp_path: Path) -> None:
    escaped = '{"permissions":{"allow":["\\u0063ommand(regex:.*)"]}}'
    assert json.loads(escaped)["permissions"]["allow"] == ["command(regex:.*)"]
    assert grants_commands(["--settings", escaped])
    assert grants_commands(["--settings=" + escaped])
    f = tmp_path / "escaped.json"
    f.write_text(escaped, encoding="utf-8")
    assert grants_commands(["--settings", str(f)])
    assert grants_commands(["--settings", "relative.json"])  # agy would resolve it inside the worktree
    assert grants_commands(["--settings", "{not json"])
    assert grants_commands(["--mode=ALWAYS-PROCEED"])
    a = adapter(monkeypatch, sandbox=False, opt_in=False, permission_args={"custom": ["--mode", "plan", "--settings", escaped]})
    with pytest.raises(BridgeError):
        a.permission_args("custom")


async def test_agy_settings_files_with_command_rules_close_the_gate(monkeypatch, tmp_path: Path) -> None:
    import agent_bridge.adapters.antigravity as agy_mod
    from agent_bridge.adapters.base import RunRequest
    from agent_bridge.processes.windows import ResolvedExecutable

    user = tmp_path / "user-settings.json"
    monkeypatch.setattr(agy_mod, "USER_SETTINGS_FILES", (str(user),))
    a = adapter(monkeypatch, sandbox=False, opt_in=False)
    assert a.permission_args("read_only")  # no settings file: fine
    user.write_text(json.dumps({"permissions": {"allow": ["command(regex:git .*)"]}}), encoding="utf-8")
    with pytest.raises(BridgeError) as err:
        a.permission_args("read_only")
    assert str(user) in err.value.message
    user.write_text(json.dumps({"mcpServers": {"x": {"command": "node"}}}), encoding="utf-8")
    assert a.permission_args("workspace_write")  # unrelated settings are fine
    work = tmp_path / "worktree"
    (work / ".agents").mkdir(parents=True)
    (work / ".agents" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["unsandboxed(regex:.*)"]}}),
                                                    encoding="utf-8")
    req = RunRequest(task_id="t", agent_id="agy", prompt="# t", cwd=work, permission_profile="workspace_write")
    with pytest.raises(BridgeError):
        await a.build_command(req, ResolvedExecutable("agy.exe", "exe"))
    opted = adapter(monkeypatch, sandbox=False, opt_in=True)
    assert (await opted.build_command(req, ResolvedExecutable("agy.exe", "exe"))).args


async def test_resume_rechecks_allowed_repository_roots(tmp_path: Path, git_repo: Path) -> None:
    from agent_bridge.models import TaskRecord, TaskStatus, iso, utcnow

    from ..conftest import fake_config, make_manager

    config = fake_config(tmp_path)
    config.workspace.allowed_repository_roots = [str(tmp_path / "elsewhere")]
    mgr = make_manager(config)
    now = iso(utcnow()) or ""
    ws = tmp_path / "ws"
    ws.mkdir()
    mgr.storage.insert_task(TaskRecord(
        task_id="task_20260101000000_0000beef", agent="fake1", title="t", prompt="p", status=TaskStatus.SUCCEEDED,
        permission_profile="read_only", workspace_mode="worktree", repository=str(git_repo), base_ref="HEAD",
        workspace=str(ws), timeout_seconds=60, session_id="s1", created_at=now, updated_at=now, finished_at=now))
    with pytest.raises(BridgeError) as err:
        await mgr.resume("task_20260101000000_0000beef", "more", None)
    assert err.value.code == "repository_not_allowed"
    mgr.storage.close()


def test_default_profiles_still_work_without_opt_in(monkeypatch) -> None:
    a = adapter(monkeypatch, sandbox=False, opt_in=False)
    assert a.permission_args("read_only") == ["--mode", "plan"]
    assert a.permission_args("workspace_write") == ["--mode", "accept-edits"]
    assert "os" not in a.describe_enforcement("workspace_write") or a.describe_enforcement("workspace_write")["os"] == "none"


def test_opt_in_lets_advanced_args_apply_after_the_gate(monkeypatch) -> None:
    custom = ["--mode", "accept-edits", "--settings", ALLOW]
    a = adapter(monkeypatch, sandbox=False, opt_in=True, permission_args={"restricted_exec": custom})
    assert a.permission_args("restricted_exec") == custom
    assert a.describe_enforcement("restricted_exec")["os"].startswith("NONE")
    assert "user-configured args" in a.describe_enforcement("restricted_exec")["cli"]
    built_in = adapter(monkeypatch, sandbox=False, opt_in=True)
    assert "--settings" in built_in.permission_args("restricted_exec")


def test_with_os_sandbox_no_opt_in_is_needed(monkeypatch) -> None:
    a = adapter(monkeypatch, sandbox=True, opt_in=False)
    assert "--sandbox" in a.permission_args("restricted_exec")
    assert a.describe_enforcement("restricted_exec")["os"] == "agy terminal sandbox (--sandbox)"
    no_sb = adapter(monkeypatch, sandbox=True, opt_in=False, permission_args={"restricted_exec": ["--mode", "accept-edits", "--settings", ALLOW]})
    assert no_sb.permission_args("restricted_exec")
    assert "WITHOUT OS isolation" in no_sb.describe_enforcement("restricted_exec")["os"]


async def test_dispatch_is_refused_at_the_bridge_and_records_enforcement(monkeypatch, tmp_path: Path, git_repo: Path) -> None:
    from agent_bridge.models import TaskSpec

    from ..conftest import fake_config, make_manager

    monkeypatch.setattr(AntigravityAdapter, "os_sandbox_supported", staticmethod(lambda: False))
    config = fake_config(tmp_path, agy=AgentConfig(adapter="antigravity", executable="C:/none/agy.exe",
                                                    permission_args={"restricted_exec": ["--mode", "accept-edits", "--settings", ALLOW]}))
    from ..integration.test_scheduler import wait_for

    mgr = make_manager(config)
    await mgr.start()
    try:
        with pytest.raises(BridgeError) as err:
            await mgr.dispatch(TaskSpec(agent="agy", title="t", prompt="p", repository=str(git_repo), permission_profile="restricted_exec"))
        assert err.value.code == "capability_not_supported"
        agy = {a["agent"]: a for a in mgr.list_agents()["agents"]}["agy"]
        assert "restricted_exec" not in agy["permission_profiles"]
        # a dispatched task keeps the enforcement description of its dispatch time
        out = await mgr.dispatch(TaskSpec(agent="fake1", title="t", prompt="FAKE:sleep=0", repository=str(git_repo)))
        await wait_for(mgr, out["task_id"])
        events, _ = mgr.storage.get_events(out["task_id"], limit=1, event_types=["task.created"])
        recorded = events[0]["payload"]["enforcement"]
        assert recorded["prompt"].startswith("task rules")
        assert (await mgr.result(out["task_id"]))["enforcement"] == recorded
    finally:
        await mgr.shutdown()
        mgr.storage.close()
