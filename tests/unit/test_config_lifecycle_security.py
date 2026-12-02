from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.config import load_config
from agent_bridge.errors import BridgeError
from agent_bridge.models import TaskStatus as S
from agent_bridge.scheduler.lifecycle import can_transition, ensure_transition, predecessors
from agent_bridge.security.permissions import (
    find_dangerous_args,
    path_violations,
    paths_overlap,
    redact,
    validate_allowed_paths,
)


# ---------------------------------------------------------------- config
def test_defaults_register_three_agents_without_config(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("AGENT_BRIDGE_CONFIG", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nolocal"))
    cfg = load_config(None, str(tmp_path / "d"))
    assert set(cfg.agents) == {"codex", "kiro", "antigravity"}
    assert cfg.security.default_permission_profile == "read_only"
    assert cfg.security.allow_recursive_dispatch is False
    assert Path(cfg.data_dir) == (tmp_path / "d").resolve()


def test_config_defines_arbitrary_agent_set(tmp_path: Path) -> None:
    p = tmp_path / "agents.toml"
    p.write_text(
        '[bridge]\nmax_concurrent_tasks = 5\n'
        '[agents.my-claude]\nadapter = "some.module:Cls"\nexecutable = "C:/x/claude.exe"\n'
        '[agents.kiro]\nenabled = false\n',
        encoding="utf-8",
    )
    cfg = load_config(p, str(tmp_path / "d"))
    assert list(cfg.agents) == ["my-claude", "kiro"]
    assert cfg.agents["kiro"].enabled is False
    assert cfg.bridge.max_concurrent_tasks == 5


@pytest.mark.parametrize(
    "toml_text, fragment",
    [
        ('[bridge]\nsupervisor = "codex"\n', "--supervisor"),
        ('[bridge]\nunknown_key = 1\n', "invalid configuration"),
        ('[agents."Bad ID"]\nenabled = true\n', "invalid agent id"),
        ('[security]\nallow_auto_push = true\n', "never pushes"),
        ('[agents.a]\npermission_args = { admin = ["--x"] }\n', "unknown permission profile"),
        ("not toml ===", "invalid TOML"),
    ],
)
def test_config_rejects_bad_values(tmp_path: Path, toml_text: str, fragment: str) -> None:
    p = tmp_path / "agents.toml"
    p.write_text(toml_text, encoding="utf-8")
    with pytest.raises(BridgeError) as exc:
        load_config(p, str(tmp_path / "d"))
    assert exc.value.code == "config_error"
    assert fragment in exc.value.message


# ---------------------------------------------------------------- lifecycle
def test_lifecycle_transitions() -> None:
    assert can_transition(S.QUEUED, S.STARTING)
    assert can_transition(S.RUNNING, S.SUCCEEDED)
    assert can_transition(S.QUEUED, S.CANCELLED)
    assert not can_transition(S.QUEUED, S.SUCCEEDED)
    assert not can_transition(S.SUCCEEDED, S.RUNNING)
    for terminal in (S.SUCCEEDED, S.FAILED, S.TIMED_OUT, S.CANCELLED, S.INTERRUPTED):
        assert not any(can_transition(terminal, t) for t in S)
    assert predecessors(S.RUNNING) == {S.STARTING}
    with pytest.raises(BridgeError):
        ensure_transition(S.CANCELLED, S.RUNNING)


# ---------------------------------------------------------------- security
def test_redaction_of_common_secret_shapes() -> None:
    # Synthetic values are assembled at runtime so no token-shaped literal lives in the repository.
    fake_openai = "sk-" + "proj-" + "q" * 32
    fake_github = "gh" + "p_" + "Z" * 36
    fake_aws = "AK" + "IA" + "Q" * 16
    fake_jwt = "eyJ" + "h" * 20 + "." + "eyJ" + "p" * 20 + "." + "s" * 20
    samples = {
        f"key {fake_openai} end": fake_openai,
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz.123": "abcdefghijklmnop",
        "OPENAI_API_KEY=supersecretvalue123": "supersecretvalue123",
        '{"access_token": "abcdefghijk12345"}': "abcdefghijk12345",
        f"token {fake_github}": fake_github,
        f"aws {fake_aws}": fake_aws,
        f"jwt {fake_jwt}": fake_jwt,
    }
    for text, secret in samples.items():
        out = redact(text)
        assert secret not in out, out
        assert "[REDACTED]" in out
    assert redact("input_tokens: 1234 and normal text") == "input_tokens: 1234 and normal text"


def test_dangerous_flags_detected() -> None:
    args = ["--dangerously-bypass-approvals-and-sandbox", "--trust-all-tools", "-c", "sandbox_mode=danger-full-access",
            "--dangerously-skip-permissions", "--yolo", "--trust-tools=read"]
    found = find_dangerous_args(args)
    assert "--trust-tools=read" not in found
    assert len(found) == 5


def test_allowed_paths_validation_and_audit() -> None:
    assert validate_allowed_paths(["src/auth", "tests\\auth", " "]) == ["src/auth", "tests/auth"]
    for bad in ["C:/Windows", "/etc", "..\\x", "src/../../x", "\\\\server\\share"]:
        with pytest.raises(BridgeError):
            validate_allowed_paths([bad])
    changed = ["src/auth/service.py", "src/authx.py", "SRC/Auth/Other.py", "README.md"]
    assert path_violations(changed, ["src/auth"]) == ["src/authx.py", "README.md"]
    assert path_violations(changed, []) == []
    assert paths_overlap(["src/auth"], ["src"]) and not paths_overlap(["src/a"], ["src/b"])
    assert paths_overlap([], ["x"])
