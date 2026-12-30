"""Herdr terminals for the refresh, behind the interface of the Orca wrapper.

A Herdr session gets a command only over an empty input line. Nothing here clears, restores, or probes typed text, sends a
key, or passes `--force`.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from contextlib import contextmanager
from typing import Callable, Iterator, Sequence

import refresh_claims as claims
import refresh_core as core
from refresh_core import RefreshError, is_herdr
from refresh_dialog import dialog_open
from refresh_screen import claude_composer_text, input_state, screen_host

herdr_core = core.load_shared("herdr_core")
herdr_marker = core.load_shared("herdr_marker")
herdr_message = core.load_shared("herdr_message")

READ_SECONDS = 10.0
HOSTS = ("claude", "codex")
WAITING_FOR_A_PERSON = frozenset({"blocked", "error"})
BUSY_TEXT = "esc to interrupt"
EMPTY_DIGEST = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def untagged() -> dict[str, str]:
    """The environment of an `hc` write that must arrive as a host command: Herdr tags what an agent's terminal sends."""
    return {key: value for key, value in os.environ.items() if key != "HC_TERMINAL_ID"}


def handle_for(shown: dict | None) -> str | None:
    key = herdr_marker.identity(shown)
    return core.HERDR + herdr_marker.path_of(key).stem.replace("-", ":") if key else None


def own_handle() -> str | None:
    """The handle of the session that runs the refresh, in the app it runs in."""
    if os.environ.get("HC_TERMINAL_ID") and core.load_shared("session_app").current() == "herdr":
        return handle_for(herdr_core.terminal(os.environ["HC_TERMINAL_ID"], timeout=herdr_core.PATIENT_SECONDS))
    return os.environ.get("ORCA_TERMINAL_HANDLE")


def agent_of(shown: dict) -> str | None:
    front = shown.get("foreground") if isinstance(shown.get("foreground"), dict) else {}
    names = [front.get("name"), *(front.get("argv") or [])[:1], *(shown.get("argv") or [])[:1]]
    found = {os.path.basename(str(name)).lstrip("-") for name in names if name}
    return next((host for host in HOSTS if host in found), None)


class Herdr:
    """The terminals of the running core on this machine."""

    def shown(self, handle: str) -> dict:
        """The terminal's record; an error when the address now names another terminal or cannot be read."""
        record = herdr_core.terminal(core.herdr_address(handle), timeout=herdr_core.PATIENT_SECONDS)
        if record is None or handle_for(record) != handle:
            raise RefreshError("terminal_gone", "Herdr no longer has this terminal, or it could not be read.")
        return record

    def terminals(self) -> list[dict]:
        listing = herdr_core.read_json("ls", timeout=READ_SECONDS)
        items = listing.get("terminals") if listing else None
        if not isinstance(items, list) or any(not isinstance(item, dict) or not isinstance(item.get("address"), str) for item in items):
            raise RefreshError("herdr_unreadable", "Herdr did not list its terminals.")
        rows = []
        for item in items:
            if item.get("state") != "live" or "/" in item["address"]:
                continue
            record = herdr_core.terminal(item["address"], timeout=herdr_core.PATIENT_SECONDS)
            handle = handle_for(record)
            if handle is None:
                raise RefreshError("herdr_unreadable", "Herdr did not describe one of its terminals.")
            front = record.get("foreground") if isinstance(record.get("foreground"), dict) else {}
            rows.append({"handle": handle, "app": "herdr", "agentIdentity": agent_of(record), "title": record.get("name") or record.get("title"),
                         "worktreePath": front.get("cwd") or record.get("cwd"), "connected": True, "writable": True, "orphaned": False,
                         "agentStatus": herdr_core.status_of(record), "statusSince": record.get("status_ms")})
        return rows

    def screen(self, handle: str) -> tuple[list[str], object]:
        """The screen lines and the text in the agent's input line, None when no input line is recognized."""
        self.shown(handle)
        answer = herdr_core.read_json("read", "--lines", "0", core.herdr_address(handle), timeout=READ_SECONDS)
        if answer is None or not isinstance(answer.get("text"), str):
            raise RefreshError("herdr_unreadable", "Herdr did not return the terminal's screen.")
        lines = answer["text"].splitlines()
        host = screen_host(lines)
        if host is None:
            return lines, None
        if input_state(host, lines) == "empty":
            return lines, ""
        return lines, claude_composer_text(lines) if host == "claude" else lines[-1]

    def draft(self, handle: str) -> object:
        return self.screen(handle)[1]

    def mail_pending(self, handle: str, *, strict: bool = False) -> bool:
        return False

    def idle(self, handle: str) -> bool:
        """Whether the program reports an ended turn; without a report, whether the screen shows an input line and no turn."""
        status = herdr_core.status_of(self.shown(handle))
        if status is not None:
            return status in ("idle", "done")
        lines, _ = self.screen(handle)
        return screen_host(lines) is not None and not any(BUSY_TEXT in line for line in lines)

    def wait_idle(self, handle: str, timeout_ms: float, track: Callable[[subprocess.Popen], None] | None = None) -> bool:
        seconds = max(1, int(timeout_ms / 1000))
        try:
            process = subprocess.Popen(["hc", "wait", core.herdr_address(handle), "--timeout", str(seconds), "--json"], env=untagged(),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            raise RefreshError("herdr_wait_failed", "Herdr could not start an idle wait.") from error
        if track:
            track(process)
        try:
            process.wait(timeout=seconds + 30)
        except subprocess.TimeoutExpired as error:
            process.kill()
            process.wait()
            raise RefreshError("herdr_wait_hung", "Herdr did not finish an idle wait.") from error
        return self.idle(handle)

    @contextmanager
    def typing_lock(self) -> Iterator[None]:
        with core.exclusive("sessions", wait_seconds=core.SESSIONS_LOCK_WAIT_SECONDS):
            yield

    def keys(self, handle: str, text: str) -> None:
        raise RefreshError("herdr_keys_refused", "The refresh sends no key to a Herdr terminal.")

    close = keys

    def send(self, handle: str, text: str) -> None:
        """Type one host command or prompt, stopped before Herdr could submit it with text the user starts to type."""
        with self.typing_lock():
            claims.refuse(handle)
            if herdr_core.status_of(self.shown(handle)) in WAITING_FOR_A_PERSON:
                raise RefreshError("agent_blocked", "The agent waits for a person.")
            try:
                sent = subprocess.run(["hc", "send", core.herdr_address(handle), text], env=untagged(), stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=herdr_message.send_seconds(), check=False)
            except subprocess.TimeoutExpired as error:
                time.sleep(herdr_message.SETTLE_SECONDS)
                if herdr_message.shows(self.screen(handle)[0], text):
                    return
                raise RefreshError("herdr_send_stopped", "Herdr held the command, so it was stopped before it was typed.") from error
            except OSError as error:
                raise RefreshError("input_not_accepted", "Herdr could not type the command.") from error
        if sent.returncode == herdr_message.BLOCKED_EXIT:
            raise RefreshError("agent_blocked", "The agent waits for a person.")
        if sent.returncode:
            raise RefreshError("input_not_accepted", "Herdr did not accept the command.")

    def first_process(self, handle: str, pid: int) -> bool:
        """Whether the agent is the terminal's own program, so that its exit ends the terminal."""
        return self.shown(handle).get("pid") == pid

    def ended(self, handle: str) -> bool:
        return self.shown(handle).get("state") == "finished"

    def restart(self, handle: str, line: str) -> str:
        """Run the resume line in a new terminal with the old one's folder, name, labels, and parent; return its handle."""
        old = self.shown(handle)
        words = shlex.split(line)
        words = ["env", *words] if "=" in words[0] else words
        options = ["--cwd", str(old.get("cwd"))]
        if old.get("name"):
            options += ["--name", str(old["name"])]
        for key, value in (old.get("labels") or {}).items():
            options += ["--label", f"{key}={value}"]
        if old.get("die_with_parent") is False:
            options.append("--outlive-parent")
        parents = [["--parent", str(old["parent"])]] if old.get("parent") else []
        for parent in [*parents, ["--no-parent"]]:
            result = core.run(["hc", "--json", "run", "--bg", *options, *parent, "--", *words], check=False, env=untagged())
            if result.returncode == 0:
                address = herdr_core_address(result.stdout)
                new = handle_for(herdr_core.terminal(address, timeout=herdr_core.PATIENT_SECONDS)) if address else None
                if new:
                    return new
                break
        raise RefreshError("resume_start_failed", "Herdr could not start the resumed session.")


def herdr_core_address(output: str) -> str | None:
    return core.load_shared("herdr_terminals").created_address(output)


class Apps:
    """The terminals of every running app. A call about one terminal goes to the app of its handle."""

    def __init__(self, orca: Callable[[], object], herdr: Herdr) -> None:
        self.factory, self.orca, self.herdr = orca, None, herdr
        self.unread: dict[str, str] = {}
        self.listed: set[str] = set()

    def of(self, handle: object) -> object:
        if is_herdr(handle):
            return self.herdr
        if self.orca is None:
            self.orca = self.factory()
        return self.orca

    def terminals(self) -> list[dict]:
        """The rows of both apps. An app that never answered is named in `unread`; one that answered before and fails now
        fails the whole list, so that its sessions do not look closed."""
        rows, errors = [], []
        for app, read in (("orca", lambda: self.of(None).terminals()), ("herdr", self.herdr.terminals)):
            try:
                rows.extend(read())
            except RefreshError as error:
                if app in self.listed:
                    raise
                errors.append(error)
                self.unread[app] = error.code
            else:
                self.listed.add(app)
                self.unread.pop(app, None)
        if len(errors) == 2:
            raise errors[0]
        return rows

    def report(self) -> dict:
        return {app: {"read": app not in self.unread, **({"reason": self.unread[app]} if app in self.unread else {})} for app in ("orca", "herdr")}

    def agent_rows(self) -> dict:
        """The turn state of each Herdr agent, in the shape of Orca's agent rows."""
        return {row["handle"]: {"state": "done" if row["agentStatus"] in ("idle", "done") else row["agentStatus"], "stateStartedAt": row["statusSince"]}
                for row in self.herdr.terminals() if row["agentStatus"]}

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(handle: object = None, *args, **options):
            return getattr(self.of(handle), name)(handle, *args, **options)
        return call


def connect(orca: Callable[[], object]) -> object:
    """The Orca wrapper alone, or both apps when a Herdr core already runs. It never starts a core."""
    return Apps(orca, Herdr()) if herdr_core.running() else orca()


def suggestion_only(handle: str, shown: str) -> bool:
    """Whether the input line shows only the suggestion that the session's own input record names, with nothing typed."""
    import hashlib

    from refresh_composer_record import read_composer_record

    record = read_composer_record(handle)
    return bool(record) and record["typed_length"] == 0 and record.get("typed_sha256") == EMPTY_DIGEST and (
        record.get("suggestion_sha256") == hashlib.sha256(shown.encode("utf-8")).hexdigest())


def input_ready(orca: object, entry: dict) -> tuple[str | None, list[str]]:
    """None when the input line of a Herdr session holds nothing typed, else the reason to wait. It types nothing."""
    lines, draft = orca.screen(entry["handle"])
    entry["observed_draft"] = draft if isinstance(draft, str) else None
    if dialog_open(lines) or screen_host(lines) != entry["host"] or not isinstance(draft, str):
        return "input_unknown", lines
    state = input_state(entry["host"], lines)
    if state == "empty" or (state == "text" and entry["host"] == "claude" and suggestion_only(entry["handle"], draft)):
        return None, lines
    return ("unsent_input" if state == "text" else "input_unknown"), lines
