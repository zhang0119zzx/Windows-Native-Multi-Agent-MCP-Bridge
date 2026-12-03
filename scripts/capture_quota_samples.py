"""Capture sanitized quota samples from the real CLIs into tests/fixtures (run manually: .venv\Scripts\python.exe scripts\capture_quota_samples.py).

Only quota fields are written. Account ids, e-mail addresses, tokens and upsell texts are dropped.
"""

import asyncio
import json
import os
from pathlib import Path

from agent_bridge import __version__
from agent_bridge.adapters.kiro import KiroAdapter, kiro_home
from agent_bridge.config import AgentConfig, BridgeConfig
from agent_bridge.processes.jsonrpc import JsonRpcClient
from agent_bridge.processes.windows import resolve_executable

OUT = Path(__file__).parents[1] / "tests" / "fixtures"


async def codex() -> None:
    exe = resolve_executable(r"%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe")
    async with JsonRpcClient(exe, ["app-server"], cwd=os.environ["TEMP"]) as rpc:
        await rpc.request("initialize", {"clientInfo": {"name": "agentbridge", "version": __version__}})
        await rpc.notify("initialized")
        result = await rpc.request("account/rateLimits/read", {})
    limits = result["rateLimits"]
    keep = {k: limits.get(k) for k in ("primary", "secondary", "credits", "planType", "rateLimitReachedType")}
    sample = {"ordinaryUsageAllowed": result.get("ordinaryUsageAllowed"), "rateLimits": keep,
              "rateLimitResetCredits": {"availableCount": (result.get("rateLimitResetCredits") or {}).get("availableCount")}}
    (OUT / "codex_real_rate_limits.json").write_text(json.dumps(sample, indent=2) + "\n", encoding="utf-8")


async def kiro() -> None:
    a = KiroAdapter("kiro", AgentConfig(), BridgeConfig())
    exe = a.resolve()
    a.ensure_profile("read_only")
    cwd = kiro_home() / "agentbridge-probe"
    cwd.mkdir(parents=True, exist_ok=True)
    async with JsonRpcClient(exe, ["acp", "--agent", a.profile_name("read_only")], cwd=cwd) as rpc:
        await rpc.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        session = await rpc.request("session/new", {"cwd": str(cwd), "mcpServers": []}, timeout=90)
        result = await rpc.request("_kiro.dev/commands/execute", {
            "sessionId": session["sessionId"], "command": {"command": "usage", "args": {}}})
    data = result.get("data") or {}
    keep = {k: data.get(k) for k in ("planName", "billingCycleReset", "overagesEnabled", "usageBreakdowns", "bonusCredits", "addOnCredits")}
    (OUT / "kiro_real_usage.json").write_text(json.dumps({"success": result.get("success"), "data": keep}, indent=2) + "\n", encoding="utf-8")


asyncio.run(codex())
asyncio.run(kiro())
print("ok")
