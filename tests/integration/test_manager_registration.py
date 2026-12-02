"""Integration tests: project-level MCP registration through the REAL scripts/register-mcp.ps1
(real PowerShell, real files). Verifies that what the script writes is what the Manager reads,
that other MCP servers survive byte-for-byte (JSON values) / verbatim (TOML text), and backups."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bridge.manager.registration import (
    CLIENTS,
    Expected,
    VENV_PYTHON,
    read_status,
    run_script,
    script_available,
)

pytestmark = pytest.mark.skipif(script_available() is not None, reason=f"registration unavailable: {script_available()}")

OTHER_JSON = {
    "mcpServers": {
        "other-server": {
            "command": "node",
            "args": ["server.js"],  # single-element array (PowerShell 5.1 pitfall)
            "env": {"WHEN": "2026-01-02T03:04:05Z", "名字": "中文值"},  # date-like string, non-ASCII
            "disabled": False,
        }
    },
    "someOtherSetting": {"nested": [1, 2, {"x": None}]},
}
OTHER_TOML = """# user comment at top
model = "gpt-x"

[mcp_servers.other]
command = "node"
args = ["other.js"]   # trailing comment

[projects.'D:\\\\x']
trust_level = "trusted"
"""


def seed(workspace: Path) -> None:
    for rel in (".kiro/settings/mcp.json", ".agents/mcp_config.json"):
        path = workspace / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(OTHER_JSON, ensure_ascii=False, indent=2), encoding="utf-8")
    codex = workspace / ".codex" / "config.toml"
    codex.parent.mkdir(parents=True, exist_ok=True)
    codex.write_text(OTHER_TOML, encoding="utf-8")


@pytest.mark.parametrize("client", list(CLIENTS))
async def test_register_update_uninstall_roundtrip(tmp_path: Path, client: str) -> None:
    workspace = tmp_path / "项目 with space"
    workspace.mkdir()
    seed(workspace)
    data_dir = tmp_path / "data dir"
    config = tmp_path / "agents.toml"
    config.write_text("", encoding="utf-8")
    exp = Expected(supervisor=client, project="proj-1", data_dir=str(data_dir), config=str(config))

    res = await run_script(client=client, workspace=workspace, supervisor=client, project="proj-1",
                           data_dir=str(data_dir), config_path=str(config), uninstall=False)
    assert res.ok, res.output
    status = read_status(workspace, client, exp)
    assert status.registered and status.consistent, (status.mismatches, res.output)
    assert status.values == {"supervisor": client, "project": "proj-1", "data_dir": str(data_dir), "config": str(config)}
    assert Path(status.command or "") == VENV_PYTHON
    target = workspace / CLIENTS[client].rel_path
    backups = list(target.parent.glob(f"{target.name}.agentbridge-backup-*"))
    assert len(backups) == 1
    assert not list(target.parent.glob("*.agentbridge-tmp-*"))

    # other servers / settings are preserved
    if CLIENTS[client].fmt == "json":
        doc = json.loads(target.read_text(encoding="utf-8"))
        assert doc["mcpServers"]["other-server"] == OTHER_JSON["mcpServers"]["other-server"]
        assert doc["someOtherSetting"] == OTHER_JSON["someOtherSetting"]
    else:
        text = target.read_text(encoding="utf-8")
        assert text.startswith(OTHER_TOML.rstrip())
        assert "--project" in text

    # update with a different supervisor id is detected as a mismatch first, then fixed with -Force
    stale = read_status(workspace, client, Expected("someone-else", "proj-1", str(data_dir), str(config)))
    assert stale.mismatches
    res = await run_script(client=client, workspace=workspace, supervisor=client, project="proj-1",
                           data_dir=str(data_dir), config_path=str(config), uninstall=False)
    assert res.ok and read_status(workspace, client, exp).consistent

    res = await run_script(client=client, workspace=workspace, supervisor=client, project="proj-1",
                           data_dir=str(data_dir), config_path=str(config), uninstall=True)
    assert res.ok, res.output
    after = read_status(workspace, client)
    assert not after.registered and after.file_exists
    if CLIENTS[client].fmt == "json":
        doc = json.loads(target.read_text(encoding="utf-8"))
        assert doc["mcpServers"] == OTHER_JSON["mcpServers"]
    else:
        assert target.read_text(encoding="utf-8").strip() == OTHER_TOML.strip()


async def test_user_level_registration_uses_repository_mode_and_writes_through_links(tmp_path: Path) -> None:
    real = tmp_path / "config" / "mcp_config.json"
    real.parent.mkdir()
    real.write_text(json.dumps(OTHER_JSON, ensure_ascii=False), encoding="utf-8")
    link = tmp_path / "antigravity" / "mcp_config.json"  # like Antigravity's migrated ~/.gemini/antigravity file
    link.parent.mkdir()
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("cannot create symbolic links here")
    data_dir, config = tmp_path / "data", tmp_path / "agents.toml"
    config.write_text("", encoding="utf-8")
    res = await run_script(client="antigravity", workspace=None, user_file=link, supervisor="antigravity", project=None,
                           data_dir=str(data_dir), config_path=str(config), uninstall=False)
    assert res.ok, res.output
    assert link.is_symlink(), "the link was replaced by a regular file"
    status = read_status(None, "antigravity", Expected("antigravity", None, str(data_dir), str(config)), file=real)
    assert status.consistent, status.mismatches
    assert "--project-from-repository" in status.args and "--project" not in status.args
    assert json.loads(real.read_text(encoding="utf-8"))["mcpServers"]["other-server"] == OTHER_JSON["mcpServers"]["other-server"]
    assert list(real.parent.glob("mcp_config.json.agentbridge-backup-*")), "backup of the link target missing"
    # a fixed --project at user level is flagged: it would apply one project's rules to every workspace
    fixed = read_status(None, "antigravity", Expected("antigravity", None, str(data_dir), str(config)), file=real)
    fixed.values["project"] = "p1"
    from agent_bridge.manager.registration import _compare

    assert any("--project-from-repository" in m for m in _compare(fixed, Expected("antigravity", None, str(data_dir), str(config))))
    res = await run_script(client="antigravity", workspace=None, user_file=link, supervisor="antigravity", project=None,
                           data_dir=str(data_dir), config_path=str(config), uninstall=True)
    assert res.ok and link.is_symlink()
    assert json.loads(real.read_text(encoding="utf-8"))["mcpServers"] == OTHER_JSON["mcpServers"]


async def test_web_user_level_registration_requires_confirmation(tmp_path: Path, git_repo: Path, monkeypatch) -> None:
    from starlette.testclient import TestClient

    from agent_bridge.manager.app import create_app
    from agent_bridge.manager.config_store import ConfigStore

    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    cfg = tmp_path / "agents.toml"
    cfg.write_text(f"[agents.antigravity]\nadapter = 'antigravity'\n[agents.kiro]\nadapter = 'kiro'\n"
                   f"[projects.p]\npath = '{git_repo}'\nsupervisor = 'antigravity'\nworkers = ['kiro']\n", encoding="utf-8")
    store = ConfigStore(cfg, data_dir=str(tmp_path / "data"))
    app, mgr = create_app(store, port=8765)
    base = "http://127.0.0.1:8765"
    with TestClient(app, base_url=base) as client:
        page = client.get("/projects/p").text
        assert "用户级注册" in page and "--project-from-repository" in page
        user_file = tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"
        r = client.post("/projects/p/register-user", data={"_csrf": mgr.csrf_token}, headers={"origin": base}, follow_redirects=False)
        assert "勾选确认" in client.get(r.headers["location"]).text and not user_file.exists()
        r = client.post("/projects/p/register-user", data={"_csrf": mgr.csrf_token, "confirm_user_scope": "yes"},
                        headers={"origin": base}, follow_redirects=False)
        assert "已在用户级配置" in client.get(r.headers["location"]).text
        args = json.loads(user_file.read_text(encoding="utf-8"))["mcpServers"]["agent-bridge"]["args"]
        assert "--project-from-repository" in args and args[args.index("--supervisor") + 1] == "antigravity"
        assert "已注册（按任务仓库匹配项目）" in client.get("/projects/p").text
        r = client.post("/projects/p/unregister-user", data={"_csrf": mgr.csrf_token}, headers={"origin": base}, follow_redirects=False)
        assert "已从用户级配置" in client.get(r.headers["location"]).text
        assert "agent-bridge" not in json.loads(user_file.read_text(encoding="utf-8")).get("mcpServers", {})
    mgr.storage.close()


async def test_invalid_values_never_reach_powershell(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        await run_script(client="kiro", workspace=tmp_path, supervisor="Bad Id", project="p", data_dir=str(tmp_path),
                         config_path=None, uninstall=False)
    with pytest.raises(ValueError):
        await run_script(client="kiro", workspace=tmp_path, supervisor="kiro", project="p", data_dir='x" -Uninstall "',
                         config_path=None, uninstall=False)
    with pytest.raises(ValueError):
        await run_script(client="vscode", workspace=tmp_path, supervisor="kiro", project="p", data_dir=str(tmp_path),
                         config_path=None, uninstall=False)
