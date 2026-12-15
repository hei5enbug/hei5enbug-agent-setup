#!/usr/bin/env python3
"""Materialize the held-mail fixture, or serve as its fake Orca executable."""

import fcntl
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

TARGET = "demo-a"
NOTICE = "You have 1 orchestration message. Run `orca orchestration check --terminal demo-a`."
UNSENT = "fix the login page"
FRAME = "────────────────────────"
SESSION = "demo-session"
THREAD = "00000000-0000-0000-0000-000000000001"
CHECK_NOTICE = "Orca mail is unread. Run `orca orchestration check --environment local --terminal demo-a --json`."


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")


def prepare(repo):
    work = repo.parent
    binary = work / "fake-bin" / "orca"
    binary.parent.mkdir()
    shutil.copyfile(__file__, binary)
    binary.chmod(0o755)
    (binary.parent / "ps").symlink_to(binary.name)
    (binary.parent / "codex").symlink_to(binary.name)
    recipient = work / "fake-recipient"
    recipient.mkdir()
    for host in ("claude", "codex"):
        executable = recipient / host
        shutil.copyfile(sys.executable if sys.platform == "linux" else shutil.which("sleep"), executable)
        executable.chmod(0o755)
        if sys.platform == "darwin":
            subprocess.run(["codesign", "--force", "--sign", "-", str(executable)], check=True, capture_output=True)


def value(argv, option):
    return next((arg.partition("=")[2] if "=" in arg else argv[index + 1]
                 for index, arg in enumerate(argv) if arg.startswith(option + "=")
                 or (arg == option and index + 1 < len(argv))), None)


def seed_recipient(work, case, host):
    record = work / "orca-state" / f"{SESSION}.jsonl"
    turns = [{"type": "system", "subtype": "turn_duration"}]
    if case == "busy":
        turns.append({"type": "user", "message": {"content": "Check the build."}})
    if host == "codex":
        turns = [{"type": "session_meta", "payload": {"id": THREAD}},
                 {"type": "event_msg", "payload": {"type": "task_complete"}}]
    if case != "missing-turn":
        record.write_text("".join(json.dumps(turn) + "\n" for turn in turns), encoding="utf-8")
    markers = work / "orca-user" / "hei5enbug-agent-setup" / "terminals"
    marker = {"host": host, "transcript_path": str(record)}
    if case in {"watching", "codex-ready"} and os.environ.get("DEMO_HELD_BOOT_AGENT") == "1":
        env = {**os.environ, "ORCA_TERMINAL_HANDLE": TARGET, "CLAUDE_CODE_ENTRYPOINT": "cli"}
        for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID"):
            env.pop(key, None)
        # The recipient outlives the shell command that sends its mail.
        process_args = {"env": env, "start_new_session": True, "stdin": subprocess.DEVNULL,
                        "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        args = ["-I", "-S", "-c", "import time; time.sleep(90)"] if sys.platform == "linux" else ["90"]
        argv = [str(work / "fake-recipient" / host), *args]
        if case == "watching":
            lock = work / "state" / "hei5enbug-agent-setup" / "orca-mail" / TARGET / SESSION / "watch.lock"
            lock.parent.mkdir(parents=True)
            with lock.open("a") as fd:
                fcntl.flock(fd, fcntl.LOCK_EX)
                process = subprocess.Popen(argv, pass_fds=(fd.fileno(),), **process_args)
        else:
            process = subprocess.Popen(argv, **process_args)
        save(work / "orca-state" / "recipient-pid.json", process.pid)
        marker["written_at"] = datetime.now(timezone.utc).isoformat()
    save(markers / f"{TARGET}.json", marker)


def log_call(work, argv, body=None):
    with (work / "orca-state" / "calls.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"argv": argv, "body": body}) + "\n")


def run(argv, work, case):
    state = work / "orca-state"
    state.mkdir(exist_ok=True)
    host = "codex" if case in {"codex", "codex-ready"} else "claude"
    target = {"handle": TARGET, "agentIdentity": host, "executionHostId": "local", "status": "running"}
    command = argv[:2]
    body = value(argv, "--body")
    if command == ["orchestration", "send"] and value(argv, "--body-file") == "-":
        body = sys.stdin.read()
    log_call(work, argv, body)
    if argv == ["--version"]:
        return 0, "1.4.302"
    if command[:1] == ["status"]:
        return 0, {"app": {"running": True, "restarting": False}}
    if command == ["orchestration", "send"]:
        if argv[2:] in (["--help"], ["-h"]):
            return 0, "Usage: orca orchestration send --to <handle> --subject <text> --body-file <path>"
        if value(argv, "--to") != TARGET:
            return 1, "Unknown recipient"
        if not (state / "queued").exists():
            seed_recipient(work, case, host)
            (state / "queued").touch()
        warning = ("demo-a has not settled at its prompt; delivery waits." if host == "codex" else
                   "demo-a's terminal has typed text that is not sent yet; delivery is held until it is sent or cleared.")
        return 0, {"delivery": "held", "warning": warning} if "--json" in argv else f"Queued. {warning}"
    if command == ["terminal", "list"]:
        return 0, {"terminals": [target]}
    if command == ["terminal", "show"] and value(argv, "--terminal") == TARGET:
        return 0, {"terminal": target}
    if command == ["terminal", "read"] and value(argv, "--terminal") == TARGET and "--screen" in argv:
        if case == "unreadable-screen":
            return 1, "The rendered screen could not be read."
        draft = UNSENT if case == "typed" else NOTICE
        tail = ["› Ask Codex to do anything", "  demo-model · /tmp/work"] if host == "codex" else [FRAME, "❯", FRAME]
        if case == "typed":
            tail[1] = f"❯ {UNSENT}"
        return 0, {"terminal": {"handle": TARGET, "status": "running", "source": "screen",
                                "tail": tail, "draft": draft, "truncated": False}}
    if command == ["orchestration", "check"]:
        return 0, {"messages": []}
    return 1, "Command unavailable in the fake Orca."


def isolated_ps(argv, work):
    if argv != ["-axo", "pid=,comm="]:
        os.execv("/bin/ps", ["ps", *argv])
    try:
        pid = json.loads((work / "orca-state" / "recipient-pid.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    os.execv("/bin/ps", ["ps", "-p", str(pid), "-o", "pid=,comm="])


def fake_codex(argv, work):
    if argv[:1] == ["queue"]:
        log_call(work, ["codex", *argv])
        if argv == ["queue", "--thread", THREAD, "--message", CHECK_NOTICE]:
            print("Queued message demo")
            return 0
        return 1
    path = os.pathsep.join(folder for folder in os.environ["PATH"].split(os.pathsep)
                           if Path(folder).resolve() != work / "fake-bin")
    real = shutil.which("codex", path=path)
    if real is None:
        return 127
    os.execv(real, [real, *argv])


if __name__ == "__main__":
    executable = Path(sys.argv[0])
    if executable.name == "ps":
        isolated_ps(sys.argv[1:], executable.resolve().parents[1])
    elif executable.name == "codex":
        sys.exit(fake_codex(sys.argv[1:], executable.resolve().parents[1]))
    elif executable.name == "orca":
        code, result = run(sys.argv[1:], Path(__file__).resolve().parents[1], os.environ["DEMO_HELD_CASE"])
        if "--json" in sys.argv[1:]:
            print(json.dumps({"ok": True, "result": result} if code == 0 else {"ok": False, "error": {"message": result}}))
        else:
            print(result)
        sys.exit(code)
    else:
        prepare(Path(sys.argv[1]))
