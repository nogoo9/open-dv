"""Antigravity Stop hook: detect large implementations and prompt for test consolidation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

PROD_MODULE_THRESHOLD = 5
TEST_LOC_THRESHOLD = 500
NEW_TEST_FUNC_THRESHOLD = 10
MAX_SAVED_CONVERSATIONS = 50

_PROD_SUFFIXES = (".py", ".ts", ".tsx")
_PY_TEST_DEF_RE = re.compile(r"^(?:async\s+)?def\s+test_")
_TS_TEST_DEF_RE = re.compile(r"^\s*(?:it|test)\s*\(")


def _allow() -> dict[str, str]:
    return {"decision": "allow"}


def _state_file() -> Path:
    override = os.environ.get("OPENDV_AGY_HOOK_STATE_FILE", "").strip()
    if override:
        return Path(override)
    return Path(tempfile.gettempdir()) / "opendv_agy_test_consolidation_hook_state.json"


def _load_state() -> dict[str, str]:
    path = _state_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {}
    return {}


def _save_state(conversation_id: str, signature: str) -> None:
    if not conversation_id:
        return
    state = _load_state()
    state.pop(conversation_id, None)
    state[conversation_id] = signature
    if len(state) > MAX_SAVED_CONVERSATIONS:
        keys = list(state.keys())[-MAX_SAVED_CONVERSATIONS:]
        state = {k: state[k] for k in keys}
    path = _state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _run_git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout


def _resolve_repo_root(payload: dict[str, Any]) -> Path | None:
    candidates: list[str] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(cwd.strip())
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        for item in workspaces:
            if isinstance(item, str) and item.strip():
                candidates.append(item.strip())
    candidates.append(str(Path(__file__).resolve().parents[2]))

    for raw in candidates:
        candidate = Path(raw)
        if not candidate.exists():
            continue
        top = _run_git(candidate, "rev-parse", "--show-toplevel").strip()
        if top:
            return Path(top)
    return None


def _is_prod_module(rel_path: str) -> bool:
    return rel_path.startswith(("src/opendv/", "web/src/")) and rel_path.endswith(_PROD_SUFFIXES)


def _is_test_file(rel_path: str) -> bool:
    if rel_path.startswith("tests/") and rel_path.endswith(".py"):
        return True
    return rel_path.startswith("web/tests/") and rel_path.endswith((".ts", ".tsx"))


def _count_test_defs(lines: list[str], rel_path: str) -> int:
    if rel_path.endswith(".py"):
        return sum(1 for line in lines if _PY_TEST_DEF_RE.match(line.lstrip()))
    return sum(1 for line in lines if _TS_TEST_DEF_RE.match(line))


def _measure_changes(repo_root: Path) -> tuple[int, int, int]:
    prod_modules: set[str] = set()
    test_loc_added = 0
    new_test_funcs = 0

    numstat = _run_git(repo_root, "diff", "--numstat", "HEAD")
    for line in numstat.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added_str, _deleted_str, rel_path = parts
        rel = rel_path.replace("\\", "/")
        if _is_prod_module(rel):
            prod_modules.add(rel)
        if _is_test_file(rel) and added_str.isdigit():
            test_loc_added += int(added_str)

    test_diff = _run_git(repo_root, "diff", "-U0", "HEAD", "--", "tests/", "web/tests/")
    current_rel = ""
    for line in test_diff.splitlines():
        if line.startswith("+++ b/"):
            current_rel = line[6:].strip().replace("\\", "/")
            continue
        if line.startswith("+") and not line.startswith("+++"):
            content = line[1:]
            is_py_def = current_rel.endswith(".py") and _PY_TEST_DEF_RE.match(content.lstrip())
            is_ts_def = current_rel.endswith((".ts", ".tsx")) and _TS_TEST_DEF_RE.match(content)
            if is_py_def or is_ts_def:
                new_test_funcs += 1

    untracked = _run_git(repo_root, "ls-files", "--others", "--exclude-standard")
    for raw_rel in untracked.splitlines():
        rel = raw_rel.strip().replace("\\", "/")
        if not rel:
            continue
        if _is_prod_module(rel):
            prod_modules.add(rel)
        if _is_test_file(rel):
            file_path = repo_root / rel
            if file_path.is_file():
                try:
                    lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                test_loc_added += len(lines)
                new_test_funcs += _count_test_defs(lines, rel)

    return len(prod_modules), test_loc_added, new_test_funcs


def evaluate(payload: dict[str, Any]) -> dict[str, str]:
    """Evaluate a Stop hook payload and return a hook decision JSON object."""
    if payload.get("continuationActive"):
        return _allow()

    reason = payload.get("terminationReason")
    if isinstance(reason, str) and reason and reason != "NO_TOOL_CALL":
        return _allow()

    if payload.get("fullyIdle") is False:
        return _allow()

    repo_root = _resolve_repo_root(payload)
    if repo_root is None:
        return _allow()

    prod_modules, test_loc_added, new_test_funcs = _measure_changes(repo_root)
    triggered = (
        prod_modules >= PROD_MODULE_THRESHOLD
        or test_loc_added >= TEST_LOC_THRESHOLD
        or new_test_funcs >= NEW_TEST_FUNC_THRESHOLD
    )
    if not triggered:
        return _allow()

    signature = hashlib.sha256(
        f"{repo_root}:{prod_modules}:{test_loc_added}:{new_test_funcs}".encode()
    ).hexdigest()
    conversation_id = str(payload.get("conversationId") or "").strip()
    if conversation_id and _load_state().get(conversation_id) == signature:
        return _allow()

    _save_state(conversation_id, signature)
    return {
        "decision": "continue",
        "reason": (
            "Post-big-implementation test consolidation trigger "
            "(.agents/rules/testing-strategy-and-hygiene.md section 4): "
            f"detected {prod_modules} changed production modules, "
            f"{test_loc_added} added test LOC, and ~{new_test_funcs} new test functions. "
            "If you have not already prompted the user in this turn, briefly ask whether they "
            "want a post-implementation test consolidation pass (auditing cross-layer duplicates, "
            "internal opendv.* mocks, >1,500-LOC files, and redundant subprocess/server spawns, "
            "verified via coverage diff and fault injection) before wrapping up."
        ),
    }


def main() -> int:
    raw = sys.stdin.read().lstrip("\ufeff").strip()
    if not raw:
        print(json.dumps(_allow()))
        return 0
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            print(json.dumps(_allow()))
            return 0
        result = evaluate(payload)
    except (json.JSONDecodeError, OSError, subprocess.SubprocessError, TypeError, ValueError):
        result = _allow()
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
