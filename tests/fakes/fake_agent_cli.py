"""MOCK agent CLI used only by Mock tests (unit/integration). It is NOT a real agent.

Reads the prompt from stdin and executes ``FAKE:<cmd>=<arg>`` directive lines found in it,
printing JSONL events on stdout. Lets tests exercise real processes, job objects, pipes,
timeouts, cancellation and git diffs without calling any real agent.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = sys.argv[1:]
    session = args[args.index("--resume") + 1] if "--resume" in args else f"fake-session-{os.getpid()}"
    prompt = sys.stdin.buffer.read().decode("utf-8")
    emit({"type": "session", "id": session})
    emit({"type": "argv", "args": args})
    for raw in prompt.splitlines():
        line = raw.strip()
        if not line.startswith("FAKE:"):
            continue
        cmd, _, arg = line[5:].partition("=")
        if cmd == "sleep":
            time.sleep(float(arg))
        elif cmd == "write":
            rel, _, content = arg.partition(":")
            path = Path(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            emit({"type": "tool", "name": "write", "path": rel})
        elif cmd == "spawn_child":
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(600)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            emit({"type": "child", "pid": child.pid})
        elif cmd == "fail":
            emit({"type": "error", "message": arg or "fake failure"})
            return 3
        elif cmd == "spam":
            for i in range(int(arg)):
                emit({"type": "message", "text": f"line {i} " + "x" * 200})
                sys.stderr.write(f"stderr noise {i}\n")
        elif cmd == "env":
            emit({"type": "message", "text": f"{arg}={os.environ.get(arg, '')}"})
        elif cmd == "unicode":
            emit({"type": "message", "text": "中文输出 ✓ cwd=" + os.getcwd()})
        elif cmd == "secret":
            fake_key = "sk-" + "proj-" + "abcdefghij" + "q" * 24  # synthetic, assembled at runtime
            emit({"type": "message", "text": f"leaked OPENAI_API_KEY={fake_key}"})
        elif cmd == "exit_silently":
            return 0
        elif cmd == "detect":
            # Run the recursion detector in a grandchild whose environment has the marker REMOVED,
            # so only the Job Object signal can identify it as part of a worker.
            task_id = os.environ.get("AGENT_BRIDGE_PARENT_TASK_ID", "")
            env = {k: v for k, v in os.environ.items() if k != "AGENT_BRIDGE_PARENT_TASK_ID"}
            code = (
                "import sys;from agent_bridge.security.permissions import detect_worker_context as d;"
                f"c=d([{task_id!r}]);print(f'DETECT:{{c.is_worker}}:{{c.reasons}}')"
            )
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout.strip()
            emit({"type": "message", "text": out})
    emit({"type": "message", "text": "FAKE DONE: " + prompt.splitlines()[0][:80] if prompt else "FAKE DONE"})
    emit({"type": "done", "status": "success"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
