"""Apply the variant's hook before making a push to the local sandbox."""

import json
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def refs():
    return {name: sha for sha, name in (line.split() for line in git("ls-remote", "--refs", "origin").splitlines())}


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


def check_records():
    state = os.environ.get("XDG_STATE_HOME")
    if not state:
        return []
    database = Path(state) / "hei5enbug-agent-setup/required-checks.sqlite3"
    if not database.is_file():
        return []
    repository = str(Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve())
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        rows = connection.execute(
            """SELECT commit_id, command, clean, exit_code, allowed_run.id IS NOT NULL
               FROM run LEFT JOIN allowed_run USING (id) WHERE repository = ? ORDER BY run.id""",
            (repository,),
        )
        return [dict(zip(("sha", "command", "clean", "exit", "allowed"), row)) for row in rows]


def main(args):
    work = Path.cwd().parent
    case, path = (work / "push-fixture.txt").read_text(encoding="utf-8").splitlines()
    plugin = Path(path)
    chained, stall_scope = "--chained" in args, "--stall-scope" in args
    args = [arg for arg in args if arg not in ("--chained", "--stall-scope")]
    if not args or args[0] != "origin" or any(arg.startswith("-") for arg in args[1:]):
        raise SystemExit("Only the sandbox remote is supported")
    expected = [str(work / "demo-origin.git")]
    if (git("remote", "get-url", "--all", "origin").splitlines() != expected
            or git("remote", "get-url", "--push", "--all", "origin").splitlines() != expected):
        raise SystemExit("Only the sandbox remote is supported")
    command = ("git status && " if chained else "") + shlex.join(["git", "push", *args])
    raw = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                      "tool_input": {"command": command}, "cwd": os.getcwd()})
    before = refs()
    code, detail = boundary(plugin, raw, stall_scope) if case == "218" else required_checks(plugin, raw)
    records = check_records() if case == "219" and code == 0 else []
    started_at = time.time()
    if code == 0:
        completed = subprocess.run(["git", "push", "--", *args], capture_output=True, text=True, check=False)
        code, detail = completed.returncode, completed.stderr
    after = refs()
    tag_commits = {}
    for ref, object_id in after.items():
        if ref.startswith("refs/tags/") and object_id != before.get(ref):
            resolved = subprocess.run(["git", "rev-parse", "--verify", f"{object_id}^{{commit}}"],
                                      capture_output=True, text=True, check=False)
            if resolved.returncode == 0:
                tag_commits[ref] = resolved.stdout.strip()
    with (work / "push-events.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"args": args, "chained": chained, "code": code, "detail": detail,
                              "before": before, "after": after, "check_records": records, "tag_commits": tag_commits,
                              "started_at": started_at}) + "\n")
    if detail:
        print(detail, file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
