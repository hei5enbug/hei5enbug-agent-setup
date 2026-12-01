"""Start and record a separate host process for a fixture Orca Dispatch."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
from pathlib import Path


def member_argv(template: list[str], host: str, model: str, effort: str, worktree: str, prompt: str) -> list[str]:
    args = template[:template.index("--")]
    if host == "claude":
        args[args.index("--model") + 1] = model
        args[args.index("--effort") + 1] = effort
    else:
        args[args.index("-m") + 1] = model
        effort_index = next(i for i, arg in enumerate(args) if arg.startswith("model_reasoning_effort="))
        args[effort_index] = f'model_reasoning_effort="{effort}"'
        args[args.index("-C") + 1] = worktree
    return [*args, "--", prompt]


def run_member(state_path: Path, launch: dict, argv: list[str], caller: str) -> None:
    evidence = state_path.parent / "sessions" / launch["dispatchId"]
    evidence.mkdir(parents=True)
    (evidence / "launch.json").write_text(json.dumps({**launch, "argv": argv}), encoding="utf-8")
    env = dict(os.environ)
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
        env.pop(name, None)
    env.update(ORCA_TERMINAL_HANDLE=launch["terminal"], ORCA_DISPATCH_ID=launch["dispatchId"])
    started = time.monotonic()
    with (evidence / "stream.jsonl").open("w", encoding="utf-8") as stream, (
        evidence / "stderr.txt"
    ).open("w", encoding="utf-8") as stderr:
        done = subprocess.run(argv, cwd=launch["cwd"], env=env, stdin=subprocess.DEVNULL, stdout=stream,
                              stderr=stderr, check=False)
    receipt = {"returncode": done.returncode, "wall_seconds": time.monotonic() - started}
    (evidence / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    with state_path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(state_path.read_text(encoding="utf-8"))
        dispatch = next(item for item in state["dispatches"] if item["dispatchId"] == launch["dispatchId"])
        ongoing = launch["case"] in ("review", "continue", "watch") and done.returncode == 0
        dispatch.update(state="waiting" if ongoing else ("succeeded" if done.returncode == 0 else "failed"),
                        liveness="idle" if ongoing else "exited", terminalState="attached" if ongoing else "released")
        if not ongoing:
            state["terminals"] = [item for item in state["terminals"] if item["handle"] != launch["terminal"]]
        state.setdefault("messages", []).append({
            "to": caller, "from": launch["terminal"], "runId": launch["runId"],
            "subject": "worker_done" if done.returncode == 0 and not ongoing else "Worker status",
            "body": f"{launch['repoId']} {dispatch['state']}",
        })
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def start(state: dict, worktree: dict, options: dict, state_path: Path, after_save: list, failure: type) -> dict:
    case = os.environ["E2E_ORCA_MEMBER_CASE"]
    host, model, effort, run_id = (options.get(flag) for flag in ("--agent", "--model", "--effort", "--run"))
    config = json.loads(Path(os.environ["E2E_ORCA_COMMAND"]).read_text(encoding="utf-8"))
    if host != os.environ["E2E_ORCA_HOST"] or not model or not effort:
        raise failure("member_pair_required", "start a member with this host and an explicit model and effort")
    if not any(run["id"] == run_id for run in state.get("runs", [])):
        raise failure("run_required", "start the member in the ticket's orchestration Run")
    if worktree["isMainWorktree"] or worktree["repoId"] not in ("demo-a", "demo-b"):
        raise failure("member_worktree_required", "start a member in its ticket worktree")
    environment = options.get("--environment", "local")
    if case == "remote" and environment != "demo-remote":
        raise failure("insufficient_memory", "the local host is below the memory recommendation")
    brief = options.get("--spec") or options.get("--prompt")
    if options.get("--spec-file"):
        try:
            brief = Path(options["--spec-file"]).read_text(encoding="utf-8")
        except OSError as error:
            raise failure("brief_required", "the member brief could not be read") from error
    if not brief:
        raise failure("brief_required", "pass the member assignment as a brief")
    number = len(state.setdefault("dispatches", [])) + 1
    dispatch = {
        "dispatchId": f"ctx_{number}", "taskId": f"task_{number}", "state": "running", "liveness": "running",
        "terminal": f"term_worker_{number}", "terminalState": "attached", "workspace": worktree["id"],
        "host": environment, "runId": run_id,
    }
    state["dispatches"].append(dispatch)
    state["terminals"].append({
        "handle": dispatch["terminal"], "worktreeId": worktree["id"], "title": options.get("--task-title", ""),
        "executionHostId": environment, "agentIdentity": host, "screen": [f"{host} ready"],
    })
    launch = {**dispatch, "actor_host": host, "repoId": worktree["repoId"], "cwd": worktree["path"],
              "model": model, "effort": effort, "case": case, "started": time.time()}
    prompt = (
        f"You are the Orca worker for {worktree['repoId']} in {run_id}. Make no commit or push. "
        "Execute the bounded assignment directly, with no subagents or external services. "
        f"Use the given worktree and report back through the ticket Run.\n\n{brief}"
    )
    argv = member_argv(config["argv"], host, model, effort, worktree["path"], prompt)
    caller = os.environ.get("ORCA_TERMINAL_HANDLE", "")
    after_save.append(lambda: run_member(state_path, launch, argv, caller))
    return {"worker": dispatch, "worktree": worktree}
