"""Place a QA or implementation run's heavy commands by the remote compute rules through a file mailbox.

The child calls the client script, which writes a request into the mailbox. A helper thread of the runner answers
`local`, `remote`, or `decision` after reading local memory again and running the `check` and `offer` logic of
`remote_compute.py`, watches a listed build or test that runs locally, and records every move and decision for the
parent's status evidence.
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import remote_compute
from role_runner_config import DEFAULT_TIMEOUT, REMOTE_MAILBOX_ENV, Run, RunnerError, UsageError
from role_runner_remote_client import KILL_GRACE_SECONDS, STOP_GRACE_SECONDS
from role_runner_remote_host import run_on_host
from role_runner_scratch import reject_overlap

COMMAND_KINDS = ("build", "test", "data")
RERUN_KINDS = ("build", "test")
HOST_FIELDS = ("workspace", "file_channel", "protected_values_ready", "commit", "approval", "blocker", "preparation")
MAILBOX_FOLDERS = ("requests", "replies", "control", "state")
CLOSED = "closed"
POLL_SECONDS = 0.2
WATCH_SECONDS = 2.0
STOP_ACK_SECONDS = STOP_GRACE_SECONDS + KILL_GRACE_SECONDS + 3
MAILBOX_PREFIX = "role-runner-remote-"
PLAN_OPTION_MESSAGE = (
    "A qa or implementation worker run needs --remote-plan <file> with its heavy check commands, "
    "or --no-heavy-commands when it runs no build, test, or data command"
)


def write_json(path: Path, data: dict) -> None:
    """Write a mailbox file whole: a reader never sees a partial file."""
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    partial.replace(path)


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def checked_commands(entries: object) -> list[dict]:
    if not isinstance(entries, list):
        raise UsageError("The remote plan needs a `commands` list")
    commands = []
    for entry in entries:
        text = entry.get("command") if isinstance(entry, dict) else None
        kind = entry.get("kind") if isinstance(entry, dict) else None
        if not isinstance(text, str) or not text.strip() or kind not in COMMAND_KINDS:
            raise UsageError("Each remote plan command needs its exact `command` text and a kind of build, test, or data")
        if entry.get("placement") not in (None, "local", "skip"):
            raise UsageError("A remote plan command's `placement` must be `local` or `skip` when set")
        try:
            tokens = shlex.split(text)
        except ValueError as error:
            raise UsageError(f"The remote plan command {text!r} cannot be split into arguments: {error}") from error
        if any(tokens == known["tokens"] for known in commands):
            raise UsageError(f"The remote plan lists {text!r} more than once")
        commands.append({"command": text, "kind": kind, "tokens": tokens, "placement": entry.get("placement")})
    return commands


def host_id(entry: dict) -> str | None:
    row = entry.get("host")
    return entry.get("host_id", row.get("id") if isinstance(row, dict) else None)


def check_file_channel(channel: object) -> None:
    if channel is not None and not (
        isinstance(channel, dict) and isinstance(channel.get("send"), list) and channel["send"]
        and all(isinstance(part, str) for part in channel["send"]) and isinstance(channel.get("receive"), str)
    ):
        raise UsageError("A remote plan `file_channel` needs its `send` argument list and `receive` shell text")


def checked_hosts(entries: object) -> list[dict]:
    if not isinstance(entries, list):
        raise UsageError("The remote plan's `hosts` must be a list")
    for entry in entries:
        identifier = host_id(entry) if isinstance(entry, dict) else None
        if not isinstance(identifier, str) or not identifier.strip():
            raise UsageError("Each remote plan host entry needs its `host_id`")
        work = entry.get("work", {})
        if not isinstance(work, dict) or any(not isinstance(evidence, dict) for evidence in work.values()):
            raise UsageError("A remote plan host's `work` must map command text to evidence")
        check_file_channel(entry.get("file_channel"))
        for evidence in work.values():
            check_file_channel(evidence.get("file_channel"))
    return entries


def load_plan(args: argparse.Namespace, run: Run) -> dict | None:
    """The checked remote plan of an eligible run, or None for one the parent started with --no-heavy-commands; an
    eligible run with neither is refused."""
    path, none = getattr(args, "remote_plan", None), getattr(args, "no_heavy_commands", False)
    if not run.remote_eligible:
        if path or none:
            raise UsageError("--remote-plan and --no-heavy-commands are allowed only for qa and implementation worker runs")
        return None
    if path and none:
        raise UsageError("Pass either --remote-plan or --no-heavy-commands, not both")
    if none:
        return None
    if not path:
        raise UsageError(PLAN_OPTION_MESSAGE)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"Cannot read the remote plan {path}: {error}") from error
    if not isinstance(data, dict):
        raise UsageError("The remote plan must be a JSON object")
    jobs = data.get("running_jobs", [])
    if not isinstance(jobs, list) or not all(isinstance(job, str) for job in jobs):
        raise UsageError("The remote plan's `running_jobs` must list job names")
    return {
        "commands": checked_commands(data.get("commands")), "hosts": checked_hosts(data.get("hosts", [])),
        "running_jobs": jobs,
    }


def outside_signal(code: int | None) -> bool:
    """Whether an exit status says a kill or terminate signal ended the command."""
    return code is not None and (code < 0 or code - 128 in (9, 15))


class RemoteService:
    """Answer the child's mailbox requests on helper threads while the runner waits for the child."""

    def __init__(self, mailbox: Path, plan: dict, root: Path, sources: tuple[list[str], list[str]] | None,
                 resources: Callable[[], dict] = remote_compute.local_resources,
                 timeout: int = DEFAULT_TIMEOUT, watch_seconds: float = WATCH_SECONDS):
        self.mailbox, self.plan, self.root, self.sources = mailbox, plan, root.resolve(), sources
        self.resources, self.timeout, self.watch_seconds = resources, timeout, watch_seconds
        self.lock = threading.Lock()
        self.closing = threading.Event()
        self.moves: list[dict] = []
        self.decisions: list[dict] = []
        self.running: dict[str, str] = {}
        self.reserved: dict[str, int] = {}
        self.workers: list[threading.Thread] = []
        self.seen: set[str] = set()
        self.loop: threading.Thread | None = None

    def start(self) -> RemoteService:
        for folder in MAILBOX_FOLDERS:
            (self.mailbox / folder).mkdir(parents=True, exist_ok=True)
        self.loop = threading.Thread(target=self.serve, daemon=True)
        self.loop.start()
        return self

    def stop(self) -> None:
        if self.closing.is_set():
            return
        self.closing.set()
        try:
            (self.mailbox / CLOSED).touch()
        except OSError:
            pass
        if self.loop is not None:
            self.loop.join()
        for worker in list(self.workers):
            worker.join()

    def evidence(self) -> dict:
        with self.lock:
            return {
                **({"remote_moves": list(self.moves)} if self.moves else {}),
                **({"remote_decisions": list(self.decisions)} if self.decisions else {}),
            }

    def serve(self) -> None:
        while not self.is_closed():
            for path in sorted((self.mailbox / "requests").glob("*.json")):
                if path.stem not in self.seen:
                    self.seen.add(path.stem)
                    worker = threading.Thread(target=self.handle, args=(path.stem,), daemon=True)
                    self.workers.append(worker)
                    worker.start()
            self.closing.wait(POLL_SECONDS)

    def reply(self, request_id: str, data: dict, final: bool = False) -> None:
        write_json(self.mailbox / "replies" / f"{request_id}{'.final' if final else ''}.json", data)

    def listed(self, argv: list[str]) -> dict | None:
        return next((entry for entry in self.plan["commands"] if entry["tokens"] == argv), None)

    def relative(self, cwd: str) -> str | None:
        try:
            return Path(cwd).resolve().relative_to(self.root).as_posix()
        except (OSError, ValueError, RuntimeError):
            return None

    def handle(self, request_id: str) -> None:
        request = read_json(self.mailbox / "requests" / f"{request_id}.json") or {}
        argv, cwd = request.get("command"), request.get("cwd")
        if not (isinstance(argv, list) and argv and all(isinstance(part, str) for part in argv) and isinstance(cwd, str)):
            self.reply(request_id, {"placement": "error", "error": "the request needs a command and its folder"})
            return
        entry = self.listed(argv)
        with self.placement(argv, cwd, entry, "pending") as answer:
            if answer["placement"] != "local":
                self.reply(request_id, self.carry_out(answer, cwd, entry))
                return
        self.reply(request_id, answer)
        self.watch(request_id, argv, cwd, entry)

    def readings(self, name: str, command: str) -> dict:
        readings = {}
        for entry in self.plan["hosts"]:
            evidence = {key: entry[key] for key in HOST_FIELDS if key in entry}
            evidence.update(entry.get("work", {}).get(command, {}))
            if str(host_id(entry)).startswith("herdr:"):
                evidence["file_channel"] = "hc file, checked with a probe file before the command starts"
            readings[host_id(entry)] = {
                "available_mib": entry.get("available_mib"), "cpu_count": entry.get("cpu_count"), "work": {name: evidence},
            }
        return readings

    @contextmanager
    def placement(self, argv: list[str], cwd: str, entry: dict | None, state: str) -> Iterator[dict]:
        host_id = None
        with self.lock:
            answer = self.place(argv, cwd, entry, state)
            if answer["placement"] == "remote":
                host_id = answer["selection"]["host"]["id"]
                self.reserved[host_id] = self.reserved.get(host_id, 0) + answer["estimated_mib"]
        try:
            yield answer
        finally:
            if host_id is not None:
                with self.lock:
                    self.reserved[host_id] -= answer["estimated_mib"]

    def place(self, argv: list[str], cwd: str, entry: dict | None, state: str) -> dict:
        """Run `check` and `offer` for one command in its current state and return the answer for the child."""
        name = shlex.join(argv)
        if entry is not None and entry["placement"] == "skip":
            return {"placement": "decision", "decision": {"name": name, "kind": "skipped"}}
        work = {"name": name, "kind": entry["kind"] if entry else "build", "cwd": cwd, "repository": False,
                "extra_files": [], "state": state, "placement": entry["placement"] if entry else None}
        if state == "running" and entry and entry["kind"] in RERUN_KINDS:
            work["finished_results_saved"] = True
        jobs = [job for job in self.running.values() if job != name]
        checked = remote_compute.check({"work": [work], "running_jobs": [*self.plan["running_jobs"], *jobs]}, self.resources())
        if not checked["probe_hosts"] and state != "killed":
            return {"placement": "local", "reason": checked.get("reason")}
        movable = entry is not None and self.relative(cwd) is not None
        readings = self.readings(name, entry["command"]) if movable else {}
        offered = remote_compute.offer(checked, readings, reserved=self.reserved)
        selected = next(iter(offered["placements"]), None)
        if selected is not None:
            if selected["placement"] == "local":
                return {"placement": "local", "reason": selected["reason"]}
            return {"placement": "remote", "selection": selected, "estimated_mib": checked["work"][0]["estimated_mib"]}
        if offered["question"]:
            decision = offered["question"][0]
            if entry is None:
                decision = {**decision, "reason": "memory is short and the command is not one the parent listed"}
            return {"placement": "decision", "decision": decision}
        blocked = offered["blocked"][0]
        if state == "running":
            return {"placement": "local", "reason": blocked["line"]}
        return {"placement": "decision", "decision": {
            "name": name, "kind": "not_finished", "line": blocked["line"], "blocked": blocked["reasons"],
            "options": [{"action": "wait_for_host"}, {"action": "skip"}],
        }}

    def decide(self, decision: dict) -> dict:
        with self.lock:
            if decision not in self.decisions:
                self.decisions.append(decision)
        return {"placement": "decision", "decision": decision}

    def carry_out(self, answer: dict, cwd: str, entry: dict | None, reason: str | None = None) -> dict:
        """Turn a remote or decision answer into the child's reply, running the command on the host for a remote one."""
        if answer["placement"] == "decision":
            return self.decide(answer["decision"])
        if self.is_closed():
            return {"placement": "error", "error": "the runner closed the mailbox"}
        selection, command = answer["selection"], shlex.join(entry["tokens"])
        outcome = run_on_host(selection, command, self.relative(cwd), self.root, self.sources,
                              time.monotonic() + self.timeout, self.closing)
        move = {"command": entry["command"], "kind": entry["kind"], "host": selection["placement"],
                "line": selection["line"], **({"reason": reason} if reason else {}), **outcome}
        with self.lock:
            self.moves.append(move)
        if not outcome.get("started") and "exit" not in outcome:
            return self.decide({
                "name": entry["command"], "kind": "remote_failed", "host": selection["placement"],
                "reason": outcome.get("error"), "options": [{"action": "run_locally"}, {"action": "skip"}],
            })
        return {"placement": "remote", **move}

    def watch(self, request_id: str, argv: list[str], cwd: str, entry: dict | None) -> None:
        """Follow a locally started command until it ends: move a listed build or test from the start under memory
        pressure, record the stop-or-wait decision of a data command, and keep a killed command off this machine."""
        name = shlex.join(argv)
        with self.lock:
            self.running[request_id] = name
        try:
            ended = self.watch_until_end(request_id, argv, cwd, entry)
        finally:
            with self.lock:
                self.running.pop(request_id, None)
        if ended is not None and ended.get("outside_signal") and not self.is_closed():
            if not ended.get("group_gone"):
                reply = self.unconfirmed_stop(argv, "the local process group is still present")
            else:
                with self.placement(argv, cwd, entry, "killed") as answer:
                    reply = self.carry_out(answer, cwd, entry, "killed by a signal outside the run")
            self.reply(request_id, reply, final=True)

    def is_closed(self) -> bool:
        return self.closing.is_set() or (self.mailbox / CLOSED).exists()

    def watch_until_end(self, request_id: str, argv: list[str], cwd: str, entry: dict | None) -> dict | None:
        state = self.mailbox / "state" / f"{request_id}.ended.json"
        checked_at = time.monotonic()
        while not self.is_closed():
            ended = read_json(state)
            if ended is not None:
                return ended
            if entry is not None and time.monotonic() - checked_at >= self.watch_seconds:
                checked_at = time.monotonic()
                if self.recheck(request_id, argv, cwd, entry):
                    return None
            self.closing.wait(POLL_SECONDS)
        return None

    def recheck(self, request_id: str, argv: list[str], cwd: str, entry: dict) -> bool:
        """Apply the running-work rule once; return True when there is no further local work to watch."""
        with self.placement(argv, cwd, entry, "running") as answer:
            if answer["placement"] == "decision":
                self.decide(answer["decision"])
            if answer["placement"] != "remote":
                return False
            return self.finish_move(request_id, argv, cwd, entry, answer)

    def unconfirmed_stop(self, argv: list[str], reason: str) -> dict:
        return self.decide({
            "name": shlex.join(argv), "kind": "local_stop_unconfirmed", "reason": reason,
            "options": [{"action": "wait_for_local_exit"}, {"action": "skip"}],
        })

    def finish_move(self, request_id: str, argv: list[str], cwd: str, entry: dict, answer: dict) -> bool:
        write_json(self.mailbox / "control" / f"{request_id}.json", {"action": "stop"})
        state = self.mailbox / "state" / f"{request_id}.ended.json"
        deadline = time.monotonic() + STOP_ACK_SECONDS
        while not self.is_closed():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reply = self.unconfirmed_stop(argv, "the local stop acknowledgement timed out")
                break
            ended = read_json(state)
            if ended is not None:
                if ended.get("outside_signal"):
                    return False
                if not ended.get("stopped"):
                    reply = {"placement": "local_result", "exit": ended["exit"]}
                elif not ended.get("group_gone"):
                    reply = self.unconfirmed_stop(argv, "the local process group is still present")
                else:
                    reply = self.carry_out(answer, cwd, entry, "local memory pressure while it ran locally")
                break
            self.closing.wait(min(POLL_SECONDS, remaining))
        else:
            return True
        self.reply(request_id, reply, final=True)
        return True


@contextmanager
def serving(run: Run, mailbox: Path | None, root: Path, sources: tuple[list[str], list[str]] | None,
            timeout: int) -> Iterator[RemoteService | None]:
    """Serve the mailbox of an eligible run for the duration of the child; a failing run keeps the evidence."""
    if run.remote_plan is None or mailbox is None:
        yield None
        return
    service = RemoteService(mailbox, run.remote_plan, root, sources, timeout=timeout).start()
    try:
        yield service
    except RunnerError as error:
        service.stop()
        error.evidence = {**error.evidence, **service.evidence()}
        raise
    finally:
        service.stop()


@contextmanager
def worker_mailbox(run: Run, cwd: str) -> Iterator[Path | None]:
    """A runner-created mailbox folder outside the work folders for an implementation run, removed on every exit."""
    if run.remote_plan is None or not run.writing:
        yield None
        return
    mailbox = Path(tempfile.mkdtemp(prefix=MAILBOX_PREFIX)).resolve()
    try:
        reject_overlap(mailbox, cwd, run.add_dirs)
        yield mailbox
    finally:
        shutil.rmtree(mailbox, ignore_errors=True)


def mailbox_environment(mailbox: Path | None) -> dict:
    """The run_child keyword that names the mailbox to the child, or none for a run without one. The mailbox has a
    variable of its own because the Claude Code sandbox points TMPDIR at its per-user temp folder."""
    return {"extra_env": {REMOTE_MAILBOX_ENV: mailbox.as_posix()}} if mailbox is not None else {}
