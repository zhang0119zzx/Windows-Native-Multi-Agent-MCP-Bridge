"""MOCK CLI that replays output RECORDED from a real agent CLI (tests/fixtures/*_real_*).

Usage (through a .cmd shim): replay_cli.py <stdout.jsonl> <stderr.txt|-> <exit_code> [agent args...]
Reads and discards stdin like the real CLI, writes the recorded stdout/stderr, exits with the
recorded code, and stores the received argv in <stdout.jsonl>.argv.json next to the test's temp copy.
"""

from __future__ import annotations

import json
import os
import sys


def main() -> int:
    stdout_path, stderr_path, code = sys.argv[1], sys.argv[2], int(sys.argv[3])
    sys.stdin.buffer.read()
    argv_out = os.environ.get("REPLAY_ARGV_FILE")
    if argv_out:
        with open(argv_out, "w", encoding="utf-8") as fh:
            json.dump(sys.argv[4:], fh)
    with open(stdout_path, "rb") as fh:
        sys.stdout.buffer.write(fh.read())
    if stderr_path != "-":
        with open(stderr_path, "rb") as fh:
            sys.stderr.buffer.write(fh.read())
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
