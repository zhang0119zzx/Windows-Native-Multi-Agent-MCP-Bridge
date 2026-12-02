"""MOCK tests: configuration model additions (projects, manager) and the Manager's ConfigStore."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from agent_bridge.adapters.registry import AgentRegistry
from agent_bridge.config import load_config, parse_config_text
from agent_bridge.errors import BridgeError
from agent_bridge.manager import services as svc
from agent_bridge.manager.config_store import ConfigStore

SAMPLE = """# top comment
[bridge]
max_concurrent_tasks = 3          # keep this comment
default_timeout_seconds = 1800

[agents.codex]
adapter = "codex"   # codex comment

[agents.antigravity]
adapter = "antigravity"

# hand-written note kept by the Manager
[workspace]
auto_cleanup = false
"""


def make_store(tmp_path: Path, text: str | None = SAMPLE, crlf: bool = False) -> ConfigStore:
    path = tmp_path / "agents.toml"
    if text is not None:
        data = text.replace("\n", "\r\n") if crlf else text
        path.write_bytes(data.encode("utf-8"))
    return ConfigStore(path, data_dir=str(tmp_path / "data"))


# --------------------------------------------------------------------------- model


def test_projects_and_manager_sections_parse() -> None:
    cfg = parse_config_text("""
[manager]
port = 9000
[projects.demo]
path = 'D:\\Projects\\demo'
supervisor = "codex"
workers = ["kiro", "antigravity"]
default_permission_profile = "workspace_write"
""")
    assert cfg.manager.port == 9000
    p = cfg.projects["demo"]
    assert p.workers == ["kiro", "antigravity"] and p.supervisor == "codex"
    assert p.display_name == "demo"


@pytest.mark.parametrize("body, message", [
    ('path = "x"\nsupervisor = "codex"\nworkers = ["codex"]', "cannot also be a worker"),
    ('path = "x"\nworkers = ["kiro", "kiro"]', "duplicates"),
    ('path = "x"\ndefault_permission_profile = "custom"', "default_permission_profile"),
    ('path = "x"\nworkers = ["Bad Id"]', "invalid worker"),
])
def test_invalid_project_tables_are_rejected(body: str, message: str) -> None:
    with pytest.raises(BridgeError) as err:
        parse_config_text(f"[projects.p]\n{body}\n")
    assert message in err.value.message


def test_project_referencing_unknown_agents_still_loads() -> None:
    # Lenient on purpose: deleting an agent by hand must not stop every MCP server from starting.
    cfg = parse_config_text('[projects.p]\npath = "x"\nworkers = ["ghost"]\n')
    assert cfg.projects["p"].workers == ["ghost"]


def test_invalid_project_id_and_port() -> None:
    with pytest.raises(BridgeError):
        parse_config_text('[projects."Bad Id"]\npath = "x"\n')
    with pytest.raises(BridgeError):
        parse_config_text("[manager]\nport = 80\n")


def test_load_config_records_digest(tmp_path: Path) -> None:
    path = tmp_path / "agents.toml"
    path.write_text(SAMPLE, encoding="utf-8")
    a = load_config(path, str(tmp_path / "d"))
    path.write_text(SAMPLE + "\n# changed\n", encoding="utf-8")
    b = load_config(path, str(tmp_path / "d"))
    assert a.config_digest and b.config_digest and a.config_digest != b.config_digest
    assert a.source_path == str(path.resolve())


# --------------------------------------------------------------------------- store


def test_edit_preserves_comments_and_backs_up(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.edit(lambda doc: doc["bridge"].__setitem__("max_concurrent_tasks", 5))
    text = store.path.read_text(encoding="utf-8")
    assert "max_concurrent_tasks = 5          # keep this comment" in text
    assert "# hand-written note kept by the Manager" in text and "# codex comment" in text
    backups = store.backups()
    assert len(backups) == 1
    assert (tmp_path / backups[0]["name"]).read_text(encoding="utf-8") == SAMPLE
    assert not [p for p in tmp_path.iterdir() if ".tmp-" in p.name], "temp file left behind"
    assert store.config().bridge.max_concurrent_tasks == 5


def test_invalid_edit_writes_nothing(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(BridgeError):
        store.edit(lambda doc: doc["bridge"].__setitem__("max_concurrent_tasks", 999))
    assert store.path.read_text(encoding="utf-8") == SAMPLE
    assert store.backups() == []


def test_crlf_files_keep_crlf(tmp_path: Path) -> None:
    store = make_store(tmp_path, crlf=True)
    store.edit(lambda doc: doc["bridge"].__setitem__("default_timeout_seconds", 600))
    raw = store.path.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


def test_missing_agents_table_materializes_defaults(tmp_path: Path) -> None:
    store = make_store(tmp_path, "[bridge]\nmax_concurrent_tasks = 2\n")
    store.edit(lambda doc: svc.add_agent(doc, {"agent_id": "extra", "adapter": "kiro", "max_concurrent_tasks": "1", "enabled": "on"}))
    agents = store.config().agents
    assert set(agents) == {"codex", "kiro", "antigravity", "extra"}


def test_new_file_is_created_from_example(tmp_path: Path) -> None:
    example = tmp_path / "example.toml"
    example.write_text("# example header\n[bridge]\nmax_queued_tasks = 20\n", encoding="utf-8")
    store = ConfigStore(tmp_path / "sub" / "agents.toml", data_dir=str(tmp_path / "d"), example=example)
    assert not store.state().exists and store.state().config is not None
    store.edit(lambda doc: svc.set_default_profile(doc, "workspace_write"))
    text = store.path.read_text(encoding="utf-8")
    assert text.startswith("# example header") and "default_permission_profile" in text
    assert store.backups() == []  # nothing to back up yet


def test_restore_backup(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.edit(lambda doc: doc["bridge"].__setitem__("max_concurrent_tasks", 7))
    name = store.backups()[0]["name"]
    store.restore(name)
    assert store.path.read_text(encoding="utf-8") == SAMPLE
    assert len(store.backups()) == 2  # the pre-restore file was backed up too
    with pytest.raises(BridgeError):
        store.restore("..\\agents.toml")


def test_invalid_file_is_reported_not_raised(tmp_path: Path) -> None:
    store = make_store(tmp_path, "[bridge]\nsupervisor = 'codex'\n")
    state = store.state()
    assert state.config is None and "supervisor" in (state.error or "")


# --------------------------------------------------------------------------- services


def test_agent_crud_keeps_other_content(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.edit(lambda doc: svc.add_agent(doc, {"agent_id": "kiro2", "adapter": "kiro", "executable": "C:\\Tools\\kiro-cli.exe",
                                               "max_concurrent_tasks": "2", "enabled": "on"}))
    cfg = store.config()
    assert cfg.agents["kiro2"].executable == "C:\\Tools\\kiro-cli.exe" and cfg.agents["kiro2"].max_concurrent_tasks == 2
    store.edit(lambda doc: svc.set_agent_enabled(doc, "kiro2", False))
    assert store.config().agents["kiro2"].enabled is False
    store.edit(lambda doc: svc.update_agent(doc, "kiro2", {"adapter": "kiro", "max_concurrent_tasks": "1"}))
    assert store.config().agents["kiro2"].executable is None  # emptied field -> adapter default
    store.edit(lambda doc: svc.delete_agent(doc, store.config(), "kiro2"))
    assert "kiro2" not in store.config().agents
    assert "# codex comment" in store.path.read_text(encoding="utf-8")


def test_unknown_adapter_needs_integration_first(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(BridgeError) as err:
        store.edit(lambda doc: svc.add_agent(doc, {"agent_id": "foo", "adapter": "__custom__", "adapter_custom": "nope.mod:Foo"}))
    assert err.value.code == "adapter_not_available" and "Adapter" in err.value.message


def test_delete_agent_used_by_project_is_refused(tmp_path: Path) -> None:
    store = make_store(tmp_path, SAMPLE + '\n[projects.p]\npath = "x"\nworkers = ["antigravity"]\n')
    with pytest.raises(BridgeError) as err:
        store.edit(lambda doc: svc.delete_agent(doc, store.config(), "antigravity"))
    assert err.value.code == "agent_in_use"


def test_security_option_needs_confirmation_and_reaches_the_adapter(tmp_path: Path, monkeypatch) -> None:
    from agent_bridge.adapters.antigravity import AntigravityAdapter

    monkeypatch.setattr(AntigravityAdapter, "os_sandbox_supported", staticmethod(lambda: False))
    store = make_store(tmp_path)

    def restricted_ok() -> bool:
        adapter = AgentRegistry(store.config()).get("antigravity").adapter
        try:
            adapter.permission_args("restricted_exec")
            return True
        except BridgeError as exc:
            assert exc.code == "capability_not_supported"
            return False

    assert restricted_ok() is False  # default: refused without an OS sandbox
    with pytest.raises(BridgeError) as err:
        store.edit(lambda doc: svc.set_security_option(doc, store.config(), "antigravity", "allow_unsandboxed_exec", True, False))
    assert err.value.code == "confirmation_required"
    store.edit(lambda doc: svc.set_security_option(doc, store.config(), "antigravity", "allow_unsandboxed_exec", True, True))
    assert tomllib.loads(store.path.read_text(encoding="utf-8"))["agents"]["antigravity"]["options"]["allow_unsandboxed_exec"] is True
    assert restricted_ok() is True
    args = AgentRegistry(store.config()).get("antigravity").adapter.permission_args("restricted_exec")
    assert args[:2] == ["--mode", "accept-edits"] and "--settings" in args and "always-proceed" not in " ".join(args)
    store.edit(lambda doc: svc.set_security_option(doc, store.config(), "antigravity", "allow_unsandboxed_exec", False, False))
    assert restricted_ok() is False
    # only keys declared by the adapter can be written; other agents have none
    with pytest.raises(BridgeError):
        store.edit(lambda doc: svc.set_security_option(doc, store.config(), "antigravity", "exec_allow", True, True))
    with pytest.raises(BridgeError):
        store.edit(lambda doc: svc.set_security_option(doc, store.config(), "codex", "allow_unsandboxed_exec", True, True))


def test_codex_and_kiro_permissions_are_unchanged_by_the_option(tmp_path: Path) -> None:
    store = make_store(tmp_path, SAMPLE + "\n[agents.kiro]\nadapter = 'kiro'\n")
    before = {a: AgentRegistry(store.config()).get(a).adapter.permission_args("restricted_exec") for a in ("codex", "kiro")}
    store.edit(lambda doc: svc.set_security_option(doc, store.config(), "antigravity", "allow_unsandboxed_exec", True, True))
    after = {a: AgentRegistry(store.config()).get(a).adapter.permission_args("restricted_exec") for a in ("codex", "kiro")}
    assert before == after


def test_settings_save_and_reset(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.edit(lambda doc: svc.save_settings(doc, {
        "max_concurrent_tasks": "5", "default_timeout_seconds": "900", "data_dir": "", "worktree_root": "D:\\WT",
        "auto_cleanup": "on", "port": "8800",
    }))
    cfg = store.config()
    assert (cfg.bridge.max_concurrent_tasks, cfg.bridge.default_timeout_seconds, cfg.workspace.root, cfg.workspace.auto_cleanup,
            cfg.manager.port) == (5, 900, "D:\\WT", True, 8800)
    with pytest.raises(BridgeError):
        store.edit(lambda doc: svc.save_settings(doc, {"max_concurrent_tasks": "5", "default_timeout_seconds": "900",
                                                       "worktree_root": "relative\\path", "port": "8800"}))
    store.edit(svc.reset_settings)
    cfg = store.config()
    assert (cfg.bridge.max_concurrent_tasks, cfg.bridge.default_timeout_seconds, cfg.workspace.root, cfg.workspace.auto_cleanup,
            cfg.manager.port) == (3, 1800, None, False, 8765)
    assert "# keep this comment" in store.path.read_text(encoding="utf-8")


def test_project_update_rules(tmp_path: Path) -> None:
    from starlette.datastructures import FormData

    store = make_store(tmp_path, SAMPLE + "\n[agents.kiro]\nadapter = 'kiro'\n")
    store.edit(lambda doc: svc.add_project(doc, "p", {"name": "P", "path": str(tmp_path), "workers": []}))
    form = FormData([("supervisor", "codex"), ("workers", "kiro"), ("workers", "antigravity"), ("default_permission_profile", "workspace_write")])
    store.edit(lambda doc: svc.update_project(doc, store.config(), "p", form))
    p = store.config().projects["p"]
    assert (p.supervisor, p.workers, p.default_permission_profile) == ("codex", ["kiro", "antigravity"], "workspace_write")
    bad = FormData([("supervisor", "kiro"), ("workers", "kiro")])
    with pytest.raises(BridgeError) as err:
        store.edit(lambda doc: svc.update_project(doc, store.config(), "p", bad))
    assert "不能同时" in err.value.message
    assert store.config().projects["p"].supervisor == "codex"  # unchanged
