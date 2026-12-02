from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

FAKES = Path(__file__).parent / "fakes"
if str(FAKES) not in sys.path:
    sys.path.insert(0, str(FAKES))

from agent_bridge.adapters.registry import AgentRegistry  # noqa: E402
from agent_bridge.config import AgentConfig, BridgeConfig  # noqa: E402
from agent_bridge.scheduler.manager import TaskManager  # noqa: E402
from agent_bridge.storage.sqlite import Storage  # noqa: E402


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=AgentBridge Test", "-c", "user.email=test@example.invalid", *args],
        cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return result.stdout


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real git repository whose path contains a space and Chinese characters."""
    repo = tmp_path / "示例 repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def fake_config(tmp_path: Path, **agent_overrides: AgentConfig) -> BridgeConfig:
    agents = {
        "fake1": AgentConfig(adapter="fake_adapter:FakeAdapter", max_concurrent_tasks=1),
        "fake2": AgentConfig(adapter="fake_adapter:FakeAdapter", max_concurrent_tasks=1),
    }
    agents.update(agent_overrides)
    config = BridgeConfig(agents=agents)
    config.data_dir = str(tmp_path / "data")
    return config


@pytest.fixture
async def manager(tmp_path: Path):
    config = fake_config(tmp_path)
    storage = Storage(config.db_path)
    mgr = TaskManager(config, storage, AgentRegistry(config), supervisor="sup")
    await mgr.start()
    try:
        yield mgr
    finally:
        await mgr.shutdown()
        storage.close()


def make_manager(config: BridgeConfig, supervisor: str | None = "sup") -> TaskManager:
    return TaskManager(config, Storage(config.db_path), AgentRegistry(config), supervisor=supervisor)
