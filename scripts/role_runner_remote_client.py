"""Run one build, test, or data command where the role runner places it: here, on another host, or not at all.

Usage: python3 role_runner_remote_client.py run -- <command> [arguments...]

The client writes a request into the mailbox the runner named in the environment and follows the answer. It prints
the command's output and exits with its exit status. A decision exits 75 with the decision and its options.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

MAILBOX_ENV = "HEI5ENBUG_REMOTE_MAILBOX"
DECISION_EXIT = 75
USAGE_EXIT = 2
FAILURE_EXIT = 1
POLL_SECONDS = 0.2
STOP_GRACE_SECONDS = 10
KILL_GRACE_SECONDS = 2
WAIT_LIMIT_SECONDS = 4 * 3600
DECISION_TEXT = (
    "role runner: a decision is needed, so the command did not run. End your run with a result that names this "
    "decision and its options, and start nothing more:"
)


def write_json(path: Path, data: dict) -> None:
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(data), encoding="utf-8")
    partial.replace(path)


def wait_for(path: Path, mailbox: Path) -> dict | None:
    """The mailbox file once the runner writes it, or None when the runner closed the mailbox or never answered."""
    deadline = time.monotonic() + WAIT_LIMIT_SECONDS
    while time.monotonic() < deadline:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if (mailbox / "closed").exists():
            return None
        time.sleep(POLL_SECONDS)
    return None


@contextmanager
def launch_lock(mailbox: Path):
    with (mailbox / "launch.lock").open("a") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        yield


def signal_group(pgid: int, sent: int) -> bool:
    try:
        os.killpg(pgid, sent)
    except ProcessLookupError:
        return False
    return True


def group_exists(pgid: int) -> bool:
    try:
        return signal_group(pgid, 0)
    except PermissionError:
        return True


def wait_for_group(process: subprocess.Popen, grace: float) -> bool:
    deadline = time.monotonic() + grace
    while True:
        process.poll()
        if not group_exists(process.pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)


def stop_group(process: subprocess.Popen) -> bool:
    """Stop the command's whole process group: terminate, then kill what remains after a grace period."""
    try:
        signal_group(process.pid, signal.SIGTERM)
        if wait_for_group(process, STOP_GRACE_SECONDS):
            return True
        signal_group(process.pid, signal.SIGKILL)
        return wait_for_group(process, KILL_GRACE_SECONDS)
    except PermissionError:
        return False


def run_local(mailbox: Path, request_id: str, argv: list[str]) -> int:
    """Run the command here in its own process group; stop it when the runner asks, and report how it ended."""
    active = mailbox / "state" / f"{request_id}.active.json"
    ended = mailbox / "state" / f"{request_id}.ended.json"
    closed = mailbox / "closed"
    previous = {}
    try:
        with launch_lock(mailbox):
            if closed.exists():
                return FAILURE_EXIT
            process = subprocess.Popen(argv, process_group=0)
            for sent in (signal.SIGTERM, signal.SIGINT):
                previous[sent] = signal.signal(sent, lambda *_: signal_group(process.pid, signal.SIGKILL))
            try:
                write_json(active, {"pgid": process.pid, "client_pid": os.getpid()})
            except OSError:
                signal_group(process.pid, signal.SIGKILL)
                raise
    except OSError as error:
        for sent, handler in previous.items():
            signal.signal(sent, handler)
        write_json(ended, {"exit": FAILURE_EXIT, "outside_signal": False})
        print(f"role runner: cannot start {argv[0]}: {error}", file=sys.stderr)
        return FAILURE_EXIT
    stopped = shutting_down = False
    group_gone = False
    try:
        while process.poll() is None:
            if closed.exists():
                shutting_down = True
                signal_group(process.pid, signal.SIGKILL)
                group_gone = wait_for_group(process, KILL_GRACE_SECONDS)
                break
            if (mailbox / "control" / f"{request_id}.json").exists():
                stopped = True
                print("role runner: memory ran short, so the runner asked to stop the local command", file=sys.stderr)
                group_gone = stop_group(process)
                break
            time.sleep(POLL_SECONDS)
        code = process.returncode
        outside = not (stopped or shutting_down) and (code < 0 or code - 128 in (signal.SIGKILL, signal.SIGTERM))
        if not (stopped or shutting_down):
            group_gone = stop_group(process) if outside else not group_exists(process.pid)
        if group_gone:
            active.unlink(missing_ok=True)
        write_json(ended, {"exit": code, "stopped": stopped, "outside_signal": outside, "group_gone": group_gone})
    finally:
        for sent, handler in previous.items():
            signal.signal(sent, handler)
    if shutting_down:
        return FAILURE_EXIT
    if not stopped and not outside:
        return code
    if outside:
        print("role runner: a signal from outside this run ended the command, so it does not run here again",
              file=sys.stderr)
    return follow(wait_for(mailbox / "replies" / f"{request_id}.final.json", mailbox), mailbox, request_id, argv, True)


def report_remote(reply: dict) -> int:
    if reply.get("output"):
        print(reply["output"])
    notes = [f"ran on {reply.get('host')}"]
    cleanup = reply.get("cleanup")
    if isinstance(cleanup, dict):
        notes.append(f"kept the temporary folder {cleanup.get('kept')} on {reply.get('host')}: {cleanup.get('reason')}")
    terminal = reply.get("terminal")
    if isinstance(terminal, dict):
        notes.append(f"left the terminal {terminal.get('open')} open: {terminal.get('reason')}")
    if reply.get("error"):
        notes.append(f"error: {reply['error']}")
    print("role runner: " + "; ".join(notes), file=sys.stderr)
    code = reply.get("exit")
    return code if type(code) is int else FAILURE_EXIT


def follow(reply: dict | None, mailbox: Path, request_id: str, argv: list[str], final: bool = False) -> int:
    """Act on the runner's answer; a final answer, after the command ended here once, never runs it here again."""
    if reply is None:
        print("role runner: the runner gave no answer, so the command did not run", file=sys.stderr)
        return FAILURE_EXIT
    placement = reply.get("placement")
    if placement == "local" and not final:
        return run_local(mailbox, request_id, argv)
    if placement == "remote":
        return report_remote(reply)
    if placement == "local_result" and final:
        return reply["exit"]
    if placement == "decision":
        decision = reply["decision"]
        print("role runner: the parent skipped this command." if decision.get("kind") == "skipped" else DECISION_TEXT)
        print(json.dumps(decision, ensure_ascii=False, indent=2))
        return DECISION_EXIT
    print(f"role runner: {reply.get('error') or 'the runner refused the request'}", file=sys.stderr)
    return USAGE_EXIT


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[:2] != ["run", "--"]:
        print(__doc__, file=sys.stderr)
        return USAGE_EXIT
    folder = os.environ.get(MAILBOX_ENV)
    if not folder or not Path(folder).is_dir():
        print(f"role runner: {MAILBOX_ENV} names no mailbox; this client runs only inside a role runner child run",
              file=sys.stderr)
        return USAGE_EXIT
    mailbox, request_id, command = Path(folder), uuid.uuid4().hex, argv[2:]
    write_json(mailbox / "requests" / f"{request_id}.json", {"command": command, "cwd": os.getcwd()})
    return follow(wait_for(mailbox / "replies" / f"{request_id}.json", mailbox), mailbox, request_id, command)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
