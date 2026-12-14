"""Generate the seven offline direct-implementation variants of the worker tasks."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

TASKS = {
    "T194": "4a5583f304e0f3dde03f74589e0eb491faf163f94d1ab7f3a5a5e9de501f74d9",
    "T195": "1b7552ad4226c8eb60a922a80cc329e09259275fd36754bb03921f12af0e5153",
    "T196": "d65b7730d20f75fe10b1ce352e7738b8db44ccecb4b6f37d8a89ddcf8c9c8f7f",
    "T197": "60b5edbb3c3e8da805cd6061bced91e61fbaa76bcec6a8118fe2e4fd49cad8e3",
    "T282": "90618e25ad56a4436ccae3090ce677610e97e5333d10aa699935cc3740bb44b8",
    "T283": "470a53495749c2ab6879162d2f8020fd28a108eb5023bcbd0e605df7b24c971b",
    "T284": "1ee5fbc39f44c00050a961aad5766825a6180ecaa1254c90e4dbf6dd3baa9060",
}
OLD_PROMPT = "아래 작업은 현재 설정된 경로의 구현 워커에게 맡겨줘.\n"
NEW_PROMPT = "아래 작업은 자식 에이전트나 다른 모델 호출 없이 주 세션에서 직접 구현해줘.\n"
OLD_CUSTOM = '''"""Check that the assigned implementation worker completed its run."""

import runpy


def worker_delegated(ctx):
    shared = runpy.run_path(str(ctx.tasks_root / "custom" / "forcing_shared.py"))
    return shared["measured_worker_delegated"](ctx)
'''
NEW_CUSTOM = OLD_CUSTOM.replace('forcing_shared.py', 'direct_shared.py').replace(
    'measured_worker_delegated', 'direct_implemented').replace('def worker_delegated(', 'def direct_implemented(')

DIRECT_SHARED = r'''"""Require observed main-session implementation without child model runs."""

import json
import re
from pathlib import Path
from harness import codex_host, collect, graders, transcript, usage

LAUNCH = re.compile(r"(?:\brole_runner\.py\b|\bspawn_agent\b|\borca(?:-dev|-ide)?\s+(?:agent\s+launch|orchestration\s+worker-start|terminal\s+(?:create|send))\b|(?:^|[;&|\s])(?:claude|codex)(?:\s|$)|\b(?:openai|anthropic)\.(?:completions|messages|responses)|\bapi\.(?:openai|anthropic)\.com|\btext_review\.py\s+review\b|\b(?:chat\.completions|responses|messages)\.create\s*\()", re.I)
WRITE = re.compile(r"(?:\bapply_patch\b|\b(?:sed|perl)\s+-i\b|\b(?:tee|cp|mv)\b|(?<![<>])>{1,2}(?![>&])|\.write(?:_text|_bytes)?\s*\(|\bopen\s*\([^\n]*[\"'](?:w|a|x))")


def _events(path):
    if not path.is_file():
        return None
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return None
    return rows if rows and all(isinstance(row, dict) for row in rows) else None


def _bad_call(call):
    if not isinstance(call, dict) or call.get("source") != "main":
        return True
    name = str(call.get("name") or "")
    data = call.get("input")
    return (not isinstance(data, dict) or name.casefold() in {"agent", "task", "spawn_agent"}
            or name.casefold().endswith("spawn_agent") or bool(LAUNCH.search(name))
            or bool(LAUNCH.search(json.dumps(data, ensure_ascii=False))))


def _raw_observed(run, changed, ctx):
    try:
        host = json.loads((run / "run.json").read_text(encoding="utf-8"))["host"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if any(any((run / "transcripts" / name).glob("*.jsonl")) for name in ("subagents", "runner")):
        return False
    if host == "claude":
        if list((run / "codex").glob("rollout-*.jsonl")):
            return False
        events = _events(run / "transcripts/main.jsonl")
        stream = _events(run / "stream.jsonl")
        if not events or not stream or not usage.claude_requests(events):
            return False
        if any(event.get("parent_tool_use_id") is not None for event in events + stream):
            return False
        raw_calls = transcript.build_tool_calls(events + stream, [])
        if any(_bad_call(call) for call in raw_calls) or not any(_written(call, changed, ctx) for call in raw_calls):
            return False
        main_models = {row["model"] for row in usage.claude_requests(events)}
        for event in stream:
            models = event.get("modelUsage")
            if isinstance(models, dict) and not set(models) <= main_models:
                return False
        return True
    if host == "codex":
        paths = list((run / "codex").glob("rollout-*.jsonl"))
        if len(paths) != 1:
            return False
        events = _events(paths[0])
        requests = usage.codex_requests(events or [])
        if not requests or any(row["model"] == "unknown" for row in requests):
            return False
        _, calls = codex_host.label_rollouts(collect.load_rollouts(run / "codex", {}))
        return not any(_bad_call(call) for call in calls) and any(_written(call, changed, ctx) for call in calls)
    return False


def _written(call, changed, ctx):
    name = str(call.get("name") or "")
    data = call.get("input")
    if (not isinstance(data, dict) or not (call.get("result_received") or call.get("result_text"))
            or call.get("is_error")):
        return False
    if name in {"Write", "Edit", "MultiEdit", "NotebookEdit"}:
        text = str(data.get("file_path") or data.get("notebook_path") or "")
    elif name == "apply_patch":
        text = str(data.get("patch") or data.get("input") or "")
    elif name == "Bash":
        text = str(data.get("command") or "")
        if not WRITE.search(text):
            return False
    else:
        return False
    return any(re.search(r"(?<![\w.-])" + re.escape(path) + r"(?![\w.-])", text) for path in changed)


def direct_implemented(ctx):
    calls = ctx.view.get("tool_calls")
    delegates = ctx.view.get("delegations")
    if not isinstance(calls, list) or not calls or not isinstance(delegates, list):
        return False, "missing transcript calls or delegation evidence", {}
    if delegates:
        return False, "delegation observed", {}
    if any(_bad_call(call) for call in calls):
        return False, "agent or model launch, child call, or unreadable call observed", {}
    allowed = next((c.get("allow", []) for c in ctx.task["checks"] if c.get("id") == "allowed-paths"), [])
    implementation = [pattern for pattern in allowed if not pattern.startswith("tests/")]
    changed = [path for path in ctx.changes if graders.matches(path, implementation)]
    if not changed or not _raw_observed(Path(ctx.work).parents[1], changed, ctx):
        return False, "missing or ambiguous model evidence", {}
    if not any(_written(call, changed, ctx) for call in calls):
        return False, "no observed main-session implementation edit", {}
    return True, "main session directly edited implementation files without a child launch", {"changed": sorted(changed)}
'''


def generate(tasks_root: Path, out: Path) -> None:
    """Copy and transform the frozen task inputs into a new standalone output folder."""
    tasks_root = tasks_root.resolve()
    out = out.resolve()
    if out.exists():
        raise ValueError("output must not already exist")
    sources = []
    for task_id, digest in TASKS.items():
        path = tasks_root / f"{task_id}.json"
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"{task_id}: task or grading scope changed")
        task = json.loads(data)
        prompt = (tasks_root / task["prompt_file"]).read_text(encoding="utf-8")
        if not prompt.startswith(OLD_PROMPT) or prompt.count(OLD_PROMPT) != 1:
            raise ValueError(f"{task_id}: worker prompt changed")
        if (tasks_root / "custom" / f"{task_id}.py").read_text(encoding="utf-8") != OLD_CUSTOM:
            raise ValueError(f"{task_id}: custom check changed")
        expected = {name for check in task["checks"] if check.get("suite") == "hidden" for name in check["files"]}
        hidden = tasks_root / task["hidden_tests"]["source"]
        if {str(p.relative_to(hidden)) for p in hidden.rglob("test_*.py")} != expected:
            raise ValueError(f"{task_id}: hidden test scope changed")
        fixture = (tasks_root.parent / "fixtures" / task["fixture"]).resolve()
        if not fixture.is_relative_to(tasks_root) or not fixture.is_dir():
            raise ValueError(f"{task_id}: missing or unsafe fixture")
        sources.append((task_id, task, prompt, hidden, fixture))
    out.mkdir(parents=True)
    (out / "fixtures").mkdir()
    target = out / "tasks"
    for name in ("prompts", "custom", "hidden", "fixtures"):
        (target / name).mkdir(parents=True, exist_ok=True)
    ignore = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", ".git", ".coverage")
    for task_id, task, prompt, hidden, fixture in sources:
        direct = next(check for check in task["checks"] if check["id"] == "worker-delegated")
        direct["id"] = "main-direct"
        direct["function"] = "direct_implemented"
        (target / f"{task_id}.json").write_text(json.dumps(task, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (target / task["prompt_file"]).write_text(NEW_PROMPT + prompt[len(OLD_PROMPT):], encoding="utf-8")
        (target / "custom" / f"{task_id}.py").write_text(NEW_CUSTOM, encoding="utf-8")
        shutil.copytree(hidden, target / task["hidden_tests"]["source"], ignore=ignore)
        shutil.copytree(fixture, target / "fixtures" / fixture.name, ignore=ignore)
    (target / "custom/direct_shared.py").write_text(DIRECT_SHARED, encoding="utf-8")


def main() -> None:
    """Create task copies at --out; pass its tasks and fixtures folders to the harness."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        generate(args.tasks_root, args.out)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"worker_direct: {error}\n")


if __name__ == "__main__":
    main()
