from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import hook_runtime

LEASE_SECONDS = 270
WAIT_SECONDS = 30
NATIVE_NOTICE_GRACE_SECONDS = 2
REFRESH_SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orca-plugin-refresh" / "scripts"
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,200}")


def state_path(handle: str, session: str) -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "hei5enbug-agent-setup" / "orca-mail" / handle / session


def notice_for(terminal: str) -> str:
    return f"Orca mail is unread. Run `orca orchestration check --environment local --terminal {terminal} --json`."


@contextmanager
def lock(path: Path):
    try:
        import fcntl
    except ImportError:
        yield False
        return
    with path.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def watching(handle: str, session: str) -> bool:
    if not IDENTIFIER.fullmatch(handle) or not IDENTIFIER.fullmatch(session):
        return False
    path = state_path(handle, session) / "watch.lock"
    if not path.is_file():
        return False
    with lock(path) as acquired:
        return not acquired


def peek(handle: str, *, seconds: int = 0) -> tuple[str, set[str]] | None:
    command = [os.environ.get("ORCA_CLI_COMMAND") or "orca", "orchestration", "check", "--environment", "local",
               "--terminal", handle, "--peek", "--json", "--full"]
    if seconds:
        command.extend(("--wait", "--timeout-ms", str(seconds * 1000)))
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, timeout=seconds + 2)
        payload = json.loads(result.stdout)
        row = payload["result"]
        run = row.get("runId")
        messages = row.get("messages")
        if (result.returncode or not payload.get("ok") or not isinstance(run, str) or not run
                or not isinstance(messages, list)):
            return None
        return run, {message["id"] for message in messages if isinstance(message, dict)
                     and isinstance(message.get("id"), str)}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return None


def composer_empty(handle: str, event: dict) -> bool:
    from orca_send_guard import empty_claude_composer, read_screen, wake_notice

    cwd = event.get("cwd")
    screen = read_screen(handle, cwd if isinstance(cwd, str) else "", "local")
    draft = screen.get("draft")
    return (screen.get("truncated") is not True and (not draft or isinstance(draft, str) and wake_notice(handle, draft))
            and empty_claude_composer(handle, screen))


def turn_idle(event: dict) -> bool:
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_host_record import record_state

        return record_state("claude", event.get("transcript_path")) == "idle"
    finally:
        sys.path.pop(0)


def unannounced(path: Path, mail: tuple[str, set[str]]) -> bool:
    run, unread = mail
    if not unread:
        return False
    try:
        saved = json.loads(path.read_text())
        return saved.get("run") != run or bool(unread.difference(saved["ids"]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return True


def announce(folder: Path, mail: tuple[str, set[str]]) -> bool:
    with lock(folder / "announce.lock") as acquired:
        path = folder / "announced.json"
        if not acquired or not unannounced(path, mail):
            return False
        run, unread = mail
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"run": run, "ids": sorted(unread)}))
        temporary.replace(path)
        return True


def watch(folder: Path, handle: str, event: dict, notice: str) -> int:
    signal = folder / "rearm"
    mail = None
    if not folder.is_dir():
        mail = peek(handle)
        if mail is None:
            return 0
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    with lock(folder / "watch.lock") as acquired:
        if not acquired or not (mail := mail or peek(handle)):
            return 0
        if not signal.is_file():
            signal.touch(exist_ok=True)
        deadline = time.monotonic() + LEASE_SECONDS
        while time.monotonic() < deadline:
            new = unannounced(folder / "announced.json", mail)
            if new and turn_idle(event) and composer_empty(handle, event):
                time.sleep(NATIVE_NOTICE_GRACE_SECONDS)
                if (current := peek(handle)) is not None:
                    mail = current
                if (current and current[1] and turn_idle(event) and composer_empty(handle, event)
                        and announce(folder, current)):
                    print(notice, file=sys.stderr)
                    return 2
            if mail[1]:
                time.sleep(2 if new else 5)
            seconds = min(WAIT_SECONDS, max(1, int(deadline - time.monotonic())))
            if not (mail := peek(handle, seconds=seconds)):
                time.sleep(2)
                if not (mail := peek(handle)):
                    break
    if signal.is_file():
        signal.write_text(str(time.monotonic_ns()))
    return 0


def handle(event: dict, mode: str) -> int:
    terminal = os.environ.get("ORCA_TERMINAL_HANDLE", "")
    session = event.get("session_id")
    if (not IDENTIFIER.fullmatch(terminal) or not isinstance(session, str) or not IDENTIFIER.fullmatch(session)
            or os.environ.get("CLAUDE_CODE_ENTRYPOINT", "cli") != "cli" or event.get("agent_id")
            or event.get("tool_name")):
        return 0
    folder = state_path(terminal, session)
    signal = folder / "rearm"
    if event.get("hook_event_name") == "FileChanged" and (event.get("file_path") != str(signal)
                                                         or event.get("event") == "unlink"):
        return 0
    if mode == "stop" and event.get("stop_hook_active") is True:
        return 0
    notice = notice_for(terminal)
    if mode == "register":
        print(json.dumps({"watchPaths": [str(signal)]}))
    elif mode == "wait":
        return watch(folder, terminal, event, notice)
    elif mode == "stop":
        mail = peek(terminal)
        if mail and unannounced(folder / "announced.json", mail) and composer_empty(terminal, event):
            folder.mkdir(parents=True, mode=0o700, exist_ok=True)
            if announce(folder, mail):
                print(json.dumps({"decision": "block", "reason": notice}))
    return 0


def main(mode: str = "wait") -> int:
    try:
        event = json.load(sys.stdin)
        if mode == "event" and isinstance(event, dict):
            mode = {"SessionStart": "register", "Stop": "stop"}.get(event.get("hook_event_name"), "")
        return handle(event, mode) if isinstance(event, dict) else 0
    except (OSError, ValueError, hook_runtime.HookTimeout):
        return 0


if __name__ == "__main__":
    sys.exit(main())
