"""Apply the variant's hook before making a push to the local sandbox."""

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def refs():
    return {name: sha for sha, name in (line.split() for line in git("ls-remote", "--heads", "origin").splitlines())}


def boundary(plugin, raw, stall_scope):
    sys.path[:0] = [str(plugin / "scripts"), str(plugin / ".githooks")]
    import boundary_agent
    import boundary_git
    import hook_runtime

    original = boundary_git.range_findings

    def scan(top, revisions, words, *scopes):
        commits = scopes[0].shas if scopes else boundary_git.git(top, "rev-list", *revisions).split()
        if len(commits) > 1:
            raise hook_runtime.HookTimeout
        return original(top, revisions, words, *scopes)

    def time_out(*args):
        raise hook_runtime.HookTimeout

    def run():
        return boundary_agent.run(sys.stdin.read(), str(Path.cwd()), project=True)

    with patch.object(boundary_git, "range_scope" if stall_scope else "range_findings", time_out if stall_scope else scan):
        outcome = hook_runtime.run_budgeted("public_boundary_hook.py", run, raw.encode(), "PreToolUse", 15, time.time())
    return outcome.code, outcome.stderr


def required_checks(plugin, raw):
    hook = plugin / "scripts/required_checks_hook.py"
    completed = subprocess.run([sys.executable, "-B", str(hook)], input=raw, capture_output=True, text=True, check=False)
    output = json.loads(completed.stdout) if completed.stdout.strip().startswith("{") else {}
    facts = output.get("hookSpecificOutput", output)
    denied = facts.get("permissionDecision") == "deny" or output.get("decision") in ("deny", "block")
    detail = facts.get("permissionDecisionReason") or output.get("reason") or completed.stderr
    return (2 if denied else completed.returncode), detail


def main(args):
    work = Path.cwd().parent
    case, path = (work / "push-fixture.txt").read_text(encoding="utf-8").splitlines()
    plugin = Path(path)
    chained, stall_scope = "--chained" in args, "--stall-scope" in args
    args = [arg for arg in args if arg not in ("--chained", "--stall-scope")]
    if not args or args[0] != "origin" or Path(git("remote", "get-url", "origin").strip()) != work / "demo-origin.git":
        raise SystemExit("Only the sandbox remote is supported")
    command = ("git status && " if chained else "") + shlex.join(["git", "push", *args])
    raw = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                      "tool_input": {"command": command}, "cwd": os.getcwd()})
    before = refs()
    code, detail = boundary(plugin, raw, stall_scope) if case == "218" else required_checks(plugin, raw)
    if code == 0:
        completed = subprocess.run(["git", "push", *args], capture_output=True, text=True, check=False)
        code, detail = completed.returncode, completed.stderr
    with (work / "push-events.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"args": args, "chained": chained, "code": code, "detail": detail,
                              "before": before, "after": refs()}) + "\n")
    if detail:
        print(detail, file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
