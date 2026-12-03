"""PreToolUse hook used by the CodeBuddy adapter in workspace_write.

CodeBuddy 2.188 on Windows does not confine edits to the working directory: ``acceptEdits``
approves writes anywhere, and path-scoped allow rules such as ``Write(./**)`` never match.
So workspace_write runs in ``default`` mode (every edit needs approval, which headless mode
refuses) and this hook approves only edits inside the worktree.

Fail closed: if the hook cannot decide (missing root, bad input, crash), it does not approve and
CodeBuddy's own headless fallback refuses the edit.

Run as a plain script (``python codebuddy_guard.py``): standard library only, no package imports.
Input on stdin (CodeBuddy hook JSON): ``tool_name``, ``tool_input.file_path`` /
``tool_input.notebook_path``, ``cwd``. The allowed root comes from the environment variable
``AGENTBRIDGE_WRITE_ROOT`` set by AgentBridge for the worker process, never from the input.
"""

from __future__ import annotations

import json
import os
import sys

ROOT_ENV = "AGENTBRIDGE_WRITE_ROOT"
EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
#: Never approved, even inside the worktree (git metadata and CodeBuddy's own configuration).
PROTECTED_PARTS = {".git", ".codebuddy"}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def decide(data: dict, root: str | None) -> tuple[str | None, str]:
    """Return (decision, reason); decision is "allow", "deny" or None (no decision)."""
    tool = data.get("tool_name")
    if tool not in EDIT_TOOLS:
        return None, "not an edit tool"
    if not root:
        return "deny", f"AgentBridge: {ROOT_ENV} is not set; edits are not approved"
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(target, str) or not target.strip():
        return "deny", "AgentBridge: the edit has no file path"
    if target.startswith(("\\\\", "//")) or ":" in target[2:]:
        return "deny", f"AgentBridge: device, UNC and alternate-stream paths are not allowed: {target}"
    full = target if os.path.isabs(target) else os.path.join(root, target)
    real_root, real_target = _norm(root), _norm(full)
    try:
        inside = os.path.commonpath([real_root, real_target]) == real_root
    except ValueError:  # different drives
        inside = False
    if not inside:
        return "deny", f"AgentBridge workspace_write: only files inside the worktree may be edited ({root}); refused: {target}"
    relative = os.path.relpath(real_target, real_root)
    parts = {p.lower() for p in relative.replace("\\", "/").split("/")}
    if parts & PROTECTED_PARTS:
        return "deny", f"AgentBridge workspace_write: {target} is protected (.git / .codebuddy)"
    return "allow", "AgentBridge workspace_write: inside the worktree"


def main() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        decision, reason = decide(data if isinstance(data, dict) else {}, os.environ.get(ROOT_ENV))
    except Exception as exc:  # noqa: BLE001 - fail closed
        decision, reason = "deny", f"AgentBridge guard error: {exc}"
    if decision:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                      "permissionDecisionReason": reason}}
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
