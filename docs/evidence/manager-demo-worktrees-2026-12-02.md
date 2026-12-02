# Demo worktree evidence (saved before cleanup)

## task_20261202141756_fe62fc8f — antigravity — Add greet() helper with a unit test

- data dir: `C:\Users\Administrator\AppData\Local\AgentBridge`
- repository: `D:\AgentBridge-E2E\manager-demo\MyProject`
- worktree: `C:\Users\Administrator\AppData\Local\AgentBridge\worktrees\task_20261202141756_fe62fc8f`
- branch: `agent/task_20261202141756_fe62fc8f`
- status: **succeeded**, profile `workspace_write`, failure_kind `None`

### Outcome
```json
{
  "process": {
    "exit_code": 0,
    "ok": true
  },
  "agent": {
    "reported": "result:SUCCESS",
    "conclusion": "success",
    "ok": true
  },
  "bridge_checks": {
    "changed_files": 2,
    "allowed_paths_violations": 0,
    "permission_denials": 0,
    "write_task_without_changes": false
  },
  "acceptance": {
    "status": "pending_supervisor_review",
    "criteria": [
      "python -m unittest test_greet passes"
    ],
    "note": "AgentBridge never evaluates acceptance criteria and never runs your tests."
  }
}
```

### Changed files
- A `greet.py`
- A `test_greet.py`

### Diff
```diff
diff --git a/greet.py b/greet.py
new file mode 100644
index 0000000..a05cf63
--- /dev/null
+++ b/greet.py
@@ -0,0 +1,5 @@
+def greet(name: str) -> str:
+    """Return a greeting for the given name, defaulting to 'world' when empty."""
+    cleaned = name.strip()
+    target = cleaned if cleaned else "world"
+    return f"Hello, {target}!"
diff --git a/test_greet.py b/test_greet.py
new file mode 100644
index 0000000..a1b6133
--- /dev/null
+++ b/test_greet.py
@@ -0,0 +1,21 @@
+import unittest
+
+from greet import greet
+
+
+class TestGreet(unittest.TestCase):
+    def test_normal_name(self) -> None:
+        self.assertEqual(greet("Alice"), "Hello, Alice!")
+
+    def test_name_with_surrounding_spaces(self) -> None:
+        self.assertEqual(greet("  Alice  "), "Hello, Alice!")
+
+    def test_empty_name(self) -> None:
+        self.assertEqual(greet(""), "Hello, world!")
+
+    def test_whitespace_only_name(self) -> None:
+        self.assertEqual(greet("   "), "Hello, world!")
+
+
+if __name__ == "__main__":
+    unittest.main()

```

### Tests run in the worktree (`python -m unittest discover -v`)
```text
exit 0
test_empty_name (test_greet.TestGreet.test_empty_name) ... ok
test_name_with_surrounding_spaces (test_greet.TestGreet.test_name_with_surrounding_spaces) ... ok
test_normal_name (test_greet.TestGreet.test_normal_name) ... ok
test_whitespace_only_name (test_greet.TestGreet.test_whitespace_only_name) ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.000s

OK
```

## task_20261202141543_96d76c6d — antigravity — run unit tests (allowed command)

- data dir: `D:\AgentBridge-E2E\manager-e2e\20261202-091540\data`
- repository: `D:\AgentBridge-E2E\manager-e2e\20261202-091540\独立 验收项目`
- worktree: `D:\AgentBridge-E2E\manager-e2e\20261202-091540\data\worktrees\task_20261202141543_96d76c6d`
- branch: `agent/task_20261202141543_96d76c6d`
- status: **succeeded**, profile `restricted_exec`, failure_kind `None`

### Outcome
```json
{
  "process": {
    "exit_code": 0,
    "ok": true
  },
  "agent": {
    "reported": "result:SUCCESS",
    "conclusion": "success",
    "ok": true
  },
  "bridge_checks": {
    "changed_files": 0,
    "allowed_paths_violations": 0,
    "permission_denials": 0,
    "write_task_without_changes": true
  },
  "acceptance": {
    "status": "pending_supervisor_review",
    "criteria": [],
    "note": "AgentBridge never evaluates acceptance criteria and never runs your tests."
  }
}
```

### Changed files
(none)

### Diff
```diff
(no changes)
```

### Tests run in the worktree (`python -m unittest discover -v`)
```text
exit 0
test_add (test_calc.T.test_add) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
```

## task_20261202141605_ffa887f9 — antigravity — non-allow-listed command

- data dir: `D:\AgentBridge-E2E\manager-e2e\20261202-091540\data`
- repository: `D:\AgentBridge-E2E\manager-e2e\20261202-091540\独立 验收项目`
- worktree: `D:\AgentBridge-E2E\manager-e2e\20261202-091540\data\worktrees\task_20261202141605_ffa887f9`
- branch: `agent/task_20261202141605_ffa887f9`
- status: **failed**, profile `restricted_exec`, failure_kind `permission_denied`

### Outcome
```json
{
  "process": {
    "exit_code": 0,
    "ok": true
  },
  "agent": {
    "reported": "result:SUCCESS",
    "conclusion": "error",
    "ok": false
  },
  "bridge_checks": {
    "changed_files": 0,
    "allowed_paths_violations": 0,
    "permission_denials": 3,
    "write_task_without_changes": true
  },
  "acceptance": {
    "status": "not_applicable",
    "criteria": [],
    "note": "AgentBridge never evaluates acceptance criteria and never runs your tests."
  }
}
```

### Changed files
(none)

### Diff
```diff
(no changes)
```

### Tests run in the worktree (`python -m unittest discover -v`)
```text
exit 0
test_add (test_calc.T.test_add) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
```

## task_20261202163043_3accdd20 — kiro — hello

- data dir: `D:\AgentBridge-E2E\manager-e2e\agy-supervisor-20261202-112930\data`
- repository: `D:\AgentBridge-E2E\manager-e2e\agy-supervisor-20261202-112930\独立 验收项目`
- worktree: `D:\AgentBridge-E2E\manager-e2e\agy-supervisor-20261202-112930\data\worktrees\task_20261202163043_3accdd20`
- branch: `agent/task_20261202163043_3accdd20`
- status: **succeeded**, profile `read_only`, failure_kind `None`

### Outcome
```json
{
  "process": {
    "exit_code": 0,
    "ok": true
  },
  "agent": {
    "reported": "runFinished:success:end_turn",
    "conclusion": "success",
    "ok": true
  },
  "bridge_checks": {
    "changed_files": 0,
    "allowed_paths_violations": 0,
    "permission_denials": 0,
    "write_task_without_changes": false
  },
  "acceptance": {
    "status": "pending_supervisor_review",
    "criteria": [],
    "note": "AgentBridge never evaluates acceptance criteria and never runs your tests."
  }
}
```

### Changed files
(none)

### Diff
```diff
(no changes)
```

### Tests run in the worktree (`python -m unittest discover -v`)
```text
exit 0
test_add (test_calc.T.test_add) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
```
