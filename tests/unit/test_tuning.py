"""Model tuning: model / reasoning effort / context window must be controllable AND visible.

MOCK tests: the CLI argv is produced by the real adapters, but no real agent is started. The
values verified here come from the CLIs' own ``--help`` on this machine (codex-cli 0.173:
``-c model_reasoning_effort`` / ``-c model_context_window``; kiro-cli 3.8.1 and agy 1.5.22:
``--effort``; CodeBuddy 2.188.1: ``--effort`` / ``--autocompact``).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from agent_bridge.adapters.antigravity import AntigravityAdapter
from agent_bridge.adapters.codebuddy import CodeBuddyAdapter
from agent_bridge.adapters.codex import CodexAdapter
from agent_bridge.adapters.kiro import KiroAdapter
from agent_bridge.config import AgentConfig, BridgeConfig
from agent_bridge.errors import BridgeError
from agent_bridge.manager import services as svc
from agent_bridge.manager.config_store import ConfigStore
from agent_bridge.models import TaskSpec

from ..conftest import fake_config, make_manager


def _adapter(cls, **cfg):
    return cls("x", AgentConfig(**cfg), BridgeConfig())


# --------------------------------------------------------------------------- argv per adapter
def test_codex_maps_all_three_knobs_to_config_overrides() -> None:
    a = _adapter(CodexAdapter, model="gpt-x", reasoning_effort="xhigh", context_window=400_000)
    args = a.tuning_args("gpt-x", "xhigh", 400_000)
    assert args == [
        "-m", "gpt-x",
        "-c", 'model_reasoning_effort="xhigh"',
        "-c", "model_context_window=400000",
        # auto-compaction must fire before a shrunken window overflows
        "-c", "model_auto_compact_token_limit=320000",
    ]


def test_kiro_and_antigravity_use_effort_but_have_no_context_window() -> None:
    for cls in (KiroAdapter, AntigravityAdapter):
        a = _adapter(cls)
        assert a.tuning_args("m", "high", None) == ["--model", "m", "--effort", "high"]
        with pytest.raises(BridgeError) as exc:
            a.check_tuning(None, None, 200_000)
        assert exc.value.code == "capability_not_supported"
        assert "上下文窗口" in exc.value.message


def test_codebuddy_context_window_is_the_autocompact_threshold() -> None:
    a = _adapter(CodeBuddyAdapter)
    assert a.tuning_args(None, "minimal", 150_000) == ["--effort", "minimal", "--autocompact", "150000"]
    with pytest.raises(BridgeError) as exc:
        a.check_tuning(None, None, 50_000)  # below the CLI's 100k clamp
    assert exc.value.code == "invalid_argument"


def test_unknown_effort_label_is_refused_with_the_allowed_values() -> None:
    a = _adapter(CodexAdapter)
    with pytest.raises(BridgeError) as exc:
        a.check_tuning(None, "bogus", None)
    assert exc.value.code == "invalid_argument"
    assert "low, medium, high, xhigh, max, ultra" in exc.value.message


def test_adapter_without_knobs_refuses_instead_of_ignoring() -> None:
    from fake_adapter import FakeAdapter

    a = _adapter(FakeAdapter)
    support = a.tuning_support()
    assert support.reasoning_effort.supported is False and support.context_window.supported is False
    with pytest.raises(BridgeError) as exc:
        a.check_tuning(None, "high", None)
    assert exc.value.code == "capability_not_supported"


def test_effective_tuning_reports_configured_values_and_support(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-codex-config"))  # isolate from the developer's config
    a = _adapter(CodexAdapter, reasoning_effort="high", context_window=200_000)
    tuning = a.effective_tuning()
    assert tuning["reasoning_effort"]["effective"] == "high"
    assert tuning["reasoning_effort"]["source"] == "agents.toml"
    assert tuning["reasoning_effort"]["allowed"] == ["low", "medium", "high", "xhigh", "max", "ultra"]
    assert tuning["context_window"]["range"] == [8_000, 872_000]
    assert a.effective_tuning()["model"]["effective"] is None  # nothing configured, CLI decides
    kiro = _adapter(KiroAdapter).effective_tuning()
    assert kiro["context_window"]["supported"] is False and kiro["context_window"]["task_override"] is False


def test_codex_cli_defaults_are_read_from_its_own_config(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(
        'model = "gpt-6.2-sol"\nmodel_reasoning_effort = "xhigh"\nmodel_context_window = 1000000\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(home))
    tuning = _adapter(CodexAdapter).effective_tuning()
    assert tuning["model"]["effective"] == "gpt-6.2-sol"
    assert tuning["reasoning_effort"]["effective"] == "xhigh"
    assert tuning["context_window"]["effective"] == 1_000_000
    assert "config.toml" in tuning["model"]["source"]

    # a configured value always wins over the CLI's own default
    monkeypatch.setenv("CODEX_HOME", str(home))
    own = _adapter(CodexAdapter, model="mine", reasoning_effort="low").effective_tuning()
    assert (own["model"]["effective"], own["reasoning_effort"]["effective"]) == ("mine", "low")
    assert own["context_window"]["effective"] == 1_000_000  # still from the CLI config


def test_unreadable_codex_config_is_reported_as_unknown(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "missing"))
    tuning = _adapter(CodexAdapter).effective_tuning()
    assert tuning["model"]["effective"] is None
    assert "未知" in tuning["model"]["note"]


def test_codex_flags_a_window_above_the_model_cap_and_a_dead_compact_limit(monkeypatch, tmp_path: Path) -> None:
    """Observed on this machine: config said 1000000 / 900000 while the session reported 828400
    (872000 x 95%). The pair is internally consistent with a 1M window that does not exist."""
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(
        'model = "gpt-6.2-sol"\nmodel_context_window = 1000000\nmodel_auto_compact_token_limit = 900000\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(home))
    window = _adapter(CodexAdapter).effective_tuning()["context_window"]
    assert window["effective"] == 1_000_000          # what the file says
    assert "828400" in window["note"]                # what the session really gets
    assert "自动压缩不会触发" in window["note"]        # 900000 > 828400

    (home / "config.toml").write_text('model_context_window = 400000\nmodel_auto_compact_token_limit = 320000\n',
                                      encoding="utf-8")
    ok = _adapter(CodexAdapter).effective_tuning()["context_window"]
    assert "自动压缩不会触发" not in ok["note"]


# --------------------------------------------------------------------------- dispatch path
def _tuned_config(tmp_path: Path, **cfg) -> BridgeConfig:
    config = fake_config(tmp_path, tuned=AgentConfig(adapter="fake_adapter:TunedFakeAdapter", **cfg))
    return config


async def test_dispatch_passes_tuning_to_the_cli_and_records_it(tmp_path: Path, git_repo: Path) -> None:
    mgr = make_manager(_tuned_config(tmp_path))
    await mgr.start()
    try:
        out = await mgr.dispatch(TaskSpec(
            agent="tuned", title="tuned", prompt="FAKE:sleep=0", repository=str(git_repo),
            model="model-a", reasoning_effort="high", context_window=50_000,
        ))
        task_id = out["task_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and mgr.status(task_id)["status"] not in (
            "succeeded", "failed", "timed_out", "cancelled", "interrupted"
        ):
            await _sleep()
        record = mgr.storage.get_task(task_id)
        assert record is not None and record.status.value == "succeeded", record.error if record else None
        assert (record.model, record.reasoning_effort, record.context_window) == ("model-a", "high", 50_000)

        argv = json.loads(next(line for line in mgr.logs(task_id, "stdout", 0, 200, None)["items"] if '"argv"' in line))["args"]
        assert ["--model", "model-a"] == argv[argv.index("--model"):argv.index("--model") + 2]
        assert argv[argv.index("--effort"):argv.index("--effort") + 2] == ["--effort", "high"]
        assert argv[argv.index("--context-window"):argv.index("--context-window") + 2] == ["--context-window", "50000"]

        result = await mgr.result(task_id)
        assert result["tuning"] == {
            "model": "model-a", "reasoning_effort": "high", "context_window": 50_000,
            "note": "recorded at dispatch; a value of null means the agent's own configuration (see list_agents) was used",
        }
        created = mgr.storage.get_events(task_id, limit=5, event_types=["task.created"])[0][0]
        assert created["payload"]["tuning"]["reasoning_effort"] == "high"

        listed = {a["agent"]: a for a in mgr.list_agents()["agents"]}
        tuning = listed["tuned"]["tuning"]
        assert tuning["reasoning_effort"]["allowed"] == ["low", "high"]
        assert tuning["context_window"]["range"] == [10_000, 200_000]
        assert tuning["model"]["task_override"] is True
    finally:
        await mgr.shutdown()


async def test_dispatch_refuses_values_the_cli_cannot_honour(tmp_path: Path, git_repo: Path) -> None:
    mgr = make_manager(_tuned_config(tmp_path))
    await mgr.start()
    try:
        cases = [
            (dict(reasoning_effort="max"), "invalid_argument"),        # not in the adapter's list
            (dict(context_window=5_000), "invalid_argument"),          # below the adapter's range
        ]
        for kwargs, code in cases:
            with pytest.raises(BridgeError) as exc:
                await mgr.dispatch(TaskSpec(agent="tuned", title="t", prompt="x", repository=str(git_repo), **kwargs))
            assert exc.value.code == code, (kwargs, exc.value)
        assert mgr.storage.list_tasks()[1] == 0

        # an agent whose own configuration is unsupported is refused at dispatch, not silently ignored
        cfg = fake_config(tmp_path, kiro=AgentConfig(adapter="kiro", context_window=200_000))
        kiro_mgr = make_manager(cfg)
        await kiro_mgr.start()
        try:
            with pytest.raises(BridgeError) as exc:
                await kiro_mgr.dispatch(TaskSpec(agent="kiro", title="t", prompt="x", repository=str(git_repo)))
            assert exc.value.code == "capability_not_supported"
        finally:
            await kiro_mgr.shutdown()
    finally:
        await mgr.shutdown()


async def _sleep() -> None:
    import asyncio

    await asyncio.sleep(0.1)


# --------------------------------------------------------------------------- Manager writes
def _store(tmp_path: Path) -> ConfigStore:
    path = tmp_path / "agents.toml"
    path.write_text(
        "[agents.codex]\nenabled = true\nadapter = \"codex\"\n"
        "[agents.kiro]\nenabled = true\nadapter = \"kiro\"\n",
        encoding="utf-8",
    )
    return ConfigStore(path, data_dir=str(tmp_path / "data"))


def test_manager_writes_only_supported_knobs(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.edit(lambda doc: svc.update_agent(doc, "codex", {
        "adapter": "codex", "max_concurrent_tasks": "1", "enabled": "on",
        "model": "gpt-x", "reasoning_effort": "xhigh", "context_window": "400000",
    }))
    agent = store.config().agents["codex"]
    assert (agent.model, agent.reasoning_effort, agent.context_window) == ("gpt-x", "xhigh", 400_000)

    # clearing the fields removes the keys again (the CLI default applies)
    store.edit(lambda doc: svc.update_agent(doc, "codex", {
        "adapter": "codex", "max_concurrent_tasks": "1", "enabled": "on",
        "model": "", "reasoning_effort": "", "context_window": "",
    }))
    import tomllib

    assert tomllib.loads(store.state().text)["agents"]["codex"] == {
        "enabled": True, "adapter": "codex", "max_concurrent_tasks": 1,
    }

    with pytest.raises(BridgeError) as exc:
        store.edit(lambda doc: svc.update_agent(doc, "kiro", {
            "adapter": "kiro", "max_concurrent_tasks": "1", "enabled": "on", "context_window": "200000",
        }))
    assert exc.value.code == "capability_not_supported"
    with pytest.raises(BridgeError) as exc:
        store.edit(lambda doc: svc.update_agent(doc, "codex", {
            "adapter": "codex", "max_concurrent_tasks": "1", "enabled": "on", "reasoning_effort": "bogus",
        }))
    assert exc.value.code == "invalid_argument"
