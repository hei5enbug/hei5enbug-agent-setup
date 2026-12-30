"""Run one listed heavy command on another host, in a new temporary folder that holds only the source snapshot."""

from __future__ import annotations

import base64
import json
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import herdr_machines
import remote_compute
from role_runner_config import RunnerError
from role_runner_scratch import listed_sources

TERMINAL_TITLE = "role-runner-remote"
ORCA_TIMEOUT_SECONDS = 60
SEND_TIMEOUT_SECONDS = 600
READ_SECONDS = 1.0
READ_LIMIT = 500
OUTPUT_LIMIT = 200_000
FAILURE_DETAIL = 500
HERDR_WAIT_SECONDS = "5"


class RemoteFailure(Exception):
    pass


def orca(host: dict, command: list[str]) -> dict:
    """Run one Orca command on the host's route and return its JSON reply."""
    argv = remote_compute.route(host, command)
    label = " ".join(command[:2])
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=ORCA_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RemoteFailure(f"orca {label} failed: {error}") from error
    if completed.returncode:
        raise RemoteFailure(f"orca {label} exited {completed.returncode}: {completed.stderr.strip()[-FAILURE_DETAIL:]}")
    try:
        reply = json.loads(completed.stdout)
    except ValueError as error:
        raise RemoteFailure(f"orca {label} returned no JSON") from error
    return reply if isinstance(reply, dict) else {}


def terminal_of(reply: dict) -> dict:
    """The terminal fields of an Orca reply, which sit under result.terminal."""
    result = reply.get("result", reply)
    terminal = result.get("terminal", result) if isinstance(result, dict) else {}
    return terminal if isinstance(terminal, dict) else {}


def send_archive(channel: dict, archive: Path) -> None:
    """Send the archive with the parent's confirmed channel command, `{archive}` standing for its path."""
    argv = [part.replace("{archive}", archive.as_posix()) for part in channel["send"]]
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=SEND_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RemoteFailure(f"the file channel could not send the snapshot: {error}") from error
    if completed.returncode:
        detail = completed.stderr.strip()[-FAILURE_DETAIL:]
        raise RemoteFailure(f"the file channel exited {completed.returncode} while sending the snapshot: {detail}")


def remote_script(channel: dict, archive: str, relative: str, command: str, nonce: str) -> str:
    """One shell line that receives and unpacks the snapshot in a new temporary folder, runs the command there, and
    removes the folder after a successful usage check. Markers carry the nonce only in their output, never in the
    echoed input."""
    receive = channel["receive"].replace("{folder}", '"$rr_d"').replace("{name}", shlex.quote(archive))
    mark = f"__RR_%s_{{}}__"
    return " ".join([
        f"rr_d=$(mktemp -d \"${{TMPDIR:-/tmp}}/role-runner.XXXXXX\") && printf '{mark.format('DIR')} %s\\n' {nonce} \"$rr_d\" && mkdir \"$rr_d/src\" &&",
        f"({receive}) && tar -xzf \"$rr_d\"/{shlex.quote(archive)} -C \"$rr_d/src\" &&",
        f"cd \"$rr_d/src\"/{shlex.quote(relative)} && printf '{mark.format('START')}\\n' {nonce} && {command};",
        f"rr_s=$?; printf '\\n{mark.format('EXIT')} %s\\n' {nonce} \"$rr_s\"; cd /; rr_k='';",
        "if [ -z \"$rr_d\" ]; then rr_k=none;",
        "elif ! command -v lsof >/dev/null 2>&1; then rr_k='kept lsof is unavailable';",
        "elif ! cd \"$rr_d\"; then rr_k='kept the folder could not be checked'; else",
        # /bin/sh stays in the folder while lsof runs from /, so $$ is the one expected match.
        "rr_users=$(cd / && exec lsof -t +w +D \"$rr_d\" 2>&1); rr_l=$?; cd /;",
        # lsof can exit 1 when a file in the tree has no match.
        "if [ \"$rr_l\" -ne 0 ] && [ \"$rr_l\" -ne 1 ]; then rr_k=\"kept lsof exited $rr_l\";",
        "elif [ \"$rr_users\" = \"$$\" ]; then rm -rf \"$rr_d\";",
        "if [ -e \"$rr_d\" ]; then rr_k='kept the removal left files'; else rr_k=removed; fi;",
        "else rr_nl=$(printf '\\nx'); rr_nl=${rr_nl%x}; case \"$rr_users\" in",
        "*[!0-9\"$rr_nl\"]*|'') rr_k='kept lsof gave an uncertain result';;",
        "*) rr_k='kept a process still uses it';; esac; fi; fi;",
        f"printf '{mark.format('CLEANUP')} %s\\n' {nonce} \"$rr_k\"",
    ])


def marker(lines: list[str], nonce: str, kind: str) -> tuple[int, str] | None:
    pattern = re.compile(rf"^__RR_{nonce}_{kind}__(?: (.*))?$")
    for index, line in enumerate(lines):
        found = pattern.match(line.strip())
        if found:
            return index, found.group(1) or ""
    return None


def parsed_outcome(lines: list[str], nonce: str) -> dict:
    """The folder, command output, exit status, and cleanup outcome that the markers in the terminal output give."""
    folder, start, end, cleanup = (marker(lines, nonce, kind) for kind in ("DIR", "START", "EXIT", "CLEANUP"))
    outcome: dict = {"folder": folder[1] if folder else None, "started": start is not None}
    if start is None or end is None:
        outcome["error"] = "the temporary folder could not be prepared, so the command did not start"
    if end is not None:
        outcome["exit"] = int(end[1]) if end[1].isdigit() else None
        body = lines[start[0] + 1:end[0]] if start is not None else []
        outcome["output"] = "\n".join(body).rstrip("\n")[-OUTPUT_LIMIT:]
    state = cleanup[1] if cleanup else ""
    if state.startswith("kept "):
        outcome["cleanup"] = {"kept": outcome["folder"], "reason": state[len("kept "):]}
    elif state in ("removed", "none"):
        outcome["cleanup"] = state
    elif outcome["folder"]:
        outcome["cleanup"] = {"kept": outcome["folder"], "reason": "the cleanup check did not report"}
    return outcome


def read_cursor(host: dict, handle: str) -> object:
    terminal = terminal_of(orca(host, ["terminal", "read", "--terminal", handle, "--limit", "1"]))
    return terminal.get("latestCursor", terminal.get("nextCursor"))


def collect(host: dict, handle: str, cursor: object, nonce: str, lines: list[str], until: float, stop: threading.Event) -> None:
    """Page the terminal output from the cursor into `lines` until the cleanup marker appears."""
    while marker(lines, nonce, "CLEANUP") is None:
        command = ["terminal", "read", "--terminal", handle, "--limit", str(READ_LIMIT)]
        terminal = terminal_of(orca(host, command + (["--cursor", str(cursor)] if cursor is not None else [])))
        tail = [str(line) for line in terminal.get("tail") or []]
        lines[:] = lines + tail if cursor is not None else tail
        cursor = terminal.get("nextCursor", cursor)
        if marker(lines, nonce, "CLEANUP") is not None:
            return
        if stop.is_set() or time.monotonic() > until:
            raise RemoteFailure("the run ended before the remote command finished")
        if not terminal.get("limited"):
            time.sleep(READ_SECONDS)


def close_terminal(host: dict, handle: str) -> object:
    try:
        orca(host, ["terminal", "close", "--terminal", handle])
    except (RemoteFailure, ValueError) as error:
        return {"open": handle, "reason": str(error)}
    return "closed"


def start_terminal(host: dict, workspace: str) -> str:
    created = terminal_of(orca(host, ["terminal", "create", "--worktree", workspace, "--title", TERMINAL_TITLE]))
    handle = created.get("handle")
    if not isinstance(handle, str) or not handle:
        raise RemoteFailure("orca terminal create returned no terminal handle")
    return handle


def run_on_herdr(name: str, archive: Path, relative: str, command: str, nonce: str, lines: list[str], until: float,
                 stop: threading.Event, outcome: dict) -> None:
    """Send the snapshot to a checked folder on a Herdr machine, run the command there in a terminal, fill `lines` with its
    output, and remove the terminal and the folder. The output goes to a file, because a terminal keeps only part of a long one."""
    opened = herdr_machines.open_folder(name)
    if "blocker" in opened:
        raise RemoteFailure(opened["blocker"])
    folder, address = opened["workspace"], None
    try:
        herdr_machines.hc("file", "write", "--on", name, f"{folder}/{archive.name}", data=archive.read_bytes(), timeout=SEND_TIMEOUT_SECONDS)
        channel = {"receive": f"cp {shlex.quote(folder)}/{{name}} {{folder}}/{{name}}"}
        script = remote_script(channel, archive.name, relative, command, nonce).replace("${TMPDIR:-/tmp}", folder)
        started = json.loads(herdr_machines.hc("run", "--bg", "--on", name, "--cwd", folder, "--label",
                                               herdr_machines.run_label(folder), "--no-notify", "--json", "--",
                                               "/bin/sh", "-c", f"exec > {folder}/output 2>&1; {script}"))
        address = started["address"]
        while not json.loads(herdr_machines.hc("wait", address, "--timeout", HERDR_WAIT_SECONDS, "--json")).get("ended"):
            if stop.is_set() or time.monotonic() > until:
                raise RemoteFailure("the run ended before the remote command finished")
    except (herdr_machines.MachineFailure, ValueError, KeyError) as error:
        raise RemoteFailure(str(error)) from error
    finally:
        if address is not None:
            try:
                herdr_machines.hc("kill", address)
                outcome["terminal"] = "closed"
            except herdr_machines.MachineFailure as error:
                outcome["terminal"] = {"open": address, "reason": str(error)}
            try:
                lines[:] = herdr_machines.on_machine(name, "cat", f"{folder}/output").decode(errors="replace").splitlines()
            except herdr_machines.MachineFailure as error:
                outcome["output_unread"] = str(error)
        outcome["machine_cleanup"] = herdr_machines.clean(name, folder)


def run_on_host(placement: dict, command: str, relative: str, root: Path,
                sources: tuple[list[str], list[str]] | None, until: float,
                stop: threading.Event) -> dict:
    """Snapshot the source, send it over the confirmed channel, run the command on the host through the routed Orca
    terminal, close the terminal, and return the outcome; a failed or uncertain cleanup names the folder it kept."""
    host, channel, nonce = placement["host"], placement["file_channel"], uuid.uuid4().hex[:12]
    archive = f"role-runner-{nonce}.tar.gz"
    outcome: dict = {"host": host["name"]}
    lines: list[str] = []
    handle = None
    staging = Path(tempfile.mkdtemp(prefix="role-runner-archive-"))
    try:
        names, skipped = listed_sources(root, sources[0] if sources is not None else None)
        if sources is not None:
            skipped.extend(sources[1])
        try:
            remote_compute.archive_inputs(root, names, staging / archive, skipped)
        finally:
            if skipped:
                outcome["skipped_hard_links"] = sorted(set(skipped))
        if host["kind"] == "herdr":
            run_on_herdr(host["name"], staging / archive, relative, command, nonce, lines, until, stop, outcome)
            outcome.update(parsed_outcome(lines, nonce))
            return outcome
        send_archive(channel, staging / archive)
        handle = start_terminal(host, placement["workspace"])
        cursor = read_cursor(host, handle)
        script = remote_script(channel, archive, relative, command, nonce)
        encoded = base64.b64encode(script.encode()).decode("ascii")
        append_prefix = "rr_b=${rr_b}"
        chunk_size = 512 - len(append_prefix)
        prefix = "rr_b="
        send = ["terminal", "send", "--terminal", handle, "--text"]
        for offset in range(0, len(encoded), chunk_size):
            chunk = encoded[offset:offset + chunk_size]
            orca(host, [*send, f"{prefix}{chunk}", "--enter"])
            prefix = append_prefix
        orca(host, [*send, 'printf %s "$rr_b" | base64 -d | /bin/sh; unset rr_b', "--enter"])
        collect(host, handle, cursor, nonce, lines, until, stop)
        outcome.update(parsed_outcome(lines, nonce))
    except (RemoteFailure, RunnerError, OSError, ValueError) as error:
        outcome.update({key: value for key, value in parsed_outcome(lines, nonce).items() if key != "error"})
        outcome["error"] = str(error)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if "machine_cleanup" in outcome:
            done = outcome.pop("machine_cleanup")
            outcome["cleanup"] = "removed" if "removed" in done else {"kept": done["kept"], "reason": done["reason"]}
        if handle is not None:
            outcome["terminal"] = close_terminal(host, handle)
    return outcome
