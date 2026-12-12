#!/usr/bin/env python3
"""Materialize the held-mail fixture, or serve as its fake Orca executable."""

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
    sleep = work / "fake-recipient" / "claude"
    sleep.parent.mkdir()
    shutil.copyfile(shutil.which("sleep"), sleep)
    sleep.chmod(0o755)
    if sys.platform == "darwin":
        subprocess.run(["codesign", "--force", "--sign", "-", str(sleep)], check=True, capture_output=True)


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
        turns = [{"type": "event_msg", "payload": {"type": "task_complete"}}]
    if case != "missing-turn":
        record.write_text("".join(json.dumps(turn) + "\n" for turn in turns), encoding="utf-8")
    markers = work / "orca-user" / "hei5enbug-agent-setup" / "terminals"
    save(markers / f"{TARGET}.json", {"host": host, "transcript_path": str(record)})
    if case in {"idle", "stuck"} and os.environ.get("DEMO_HELD_BOOT_AGENT") == "1":
        # Supply the process identity that the real send guard checks. This process only sleeps.
        process = subprocess.Popen([str(work / "fake-recipient" / "claude"), "90"],
                                   env={**os.environ, "ORCA_TERMINAL_HANDLE": TARGET, "CLAUDE_CODE_ENTRYPOINT": "cli"},
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        save(work / "orca-state" / "recipient-pid.json", process.pid)
        save(work / "state" / "hei5enbug-agent-setup" / "composer" / f"{SESSION}.json", {
            "session_id": SESSION, "typed_length": 0, "written_at": datetime.now(timezone.utc).isoformat(),
        })


def run(argv, work, case):
    state = work / "orca-state"
    state.mkdir(exist_ok=True)
    host = "codex" if case == "codex" else "claude"
    target = {"handle": TARGET, "agentIdentity": host, "executionHostId": "local", "status": "running"}
    command = argv[:2]
    log = state / "calls.jsonl"
    body = value(argv, "--body")
    if command == ["orchestration", "send"] and value(argv, "--body-file") == "-":
        body = sys.stdin.read()
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"argv": argv, "body": body}) + "\n")
    if argv == ["--version"]:
        return 0, "1.4.302"
    if command[:1] == ["status"]:
        return 0, {"app": {"running": True, "restarting": False}}
    if command == ["orchestration", "send"]:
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
        if (state / "woken").exists() and case != "stuck":
            draft = None
        tail = ["› Ask Codex to do anything", "  demo-model · /tmp/work"] if host == "codex" else [FRAME, "❯", FRAME]
        if case == "typed":
            tail[1] = f"❯ {UNSENT}"
        return 0, {"terminal": {"handle": TARGET, "status": "running", "source": "screen",
                                "tail": tail, "draft": draft, "truncated": False}}
    if command == ["terminal", "send"] and value(argv, "--terminal") == TARGET:
        if case in {"idle", "stuck"} and value(argv, "--text") == NOTICE and "--enter" in argv:
            (state / "woken").touch()
            return 0, {"sent": True} if "--json" in argv else "Sent wake notice."
        return 1, "This fixture rejected terminal input."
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


if __name__ == "__main__":
    executable = Path(sys.argv[0])
    if executable.name == "ps":
        isolated_ps(sys.argv[1:], executable.resolve().parents[1])
    elif executable.name == "orca":
        code, result = run(sys.argv[1:], Path(__file__).resolve().parents[1], os.environ["DEMO_HELD_CASE"])
        if "--json" in sys.argv[1:]:
            print(json.dumps({"ok": True, "result": result} if code == 0 else {"ok": False, "error": {"message": result}}))
        else:
            print(result)
        sys.exit(code)
    else:
        prepare(Path(sys.argv[1]))
