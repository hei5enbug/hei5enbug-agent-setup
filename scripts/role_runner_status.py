"""The status file of one running job: a role runner run or an e2e campaign, for the session's status band to read.

A job writes `jobs/<session>/<job_id>.json` under the plugin's state folder at start, on each progress line, and at its
end. Every write is atomic and best effort: a failed write never changes the job's outcome. Without a Claude Code
session id in the environment the job writes nothing.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

KIND_RUN = "codex_run"
KIND_CAMPAIGN = "e2e_campaign"
STATE_RUNNING = "running"
STATE_QUEUED = "queued"
STATE_DONE = "done"
STATE_FAILED = "failed"
PURPOSE_LIMIT = 120
LAST_LINE_LIMIT = 200
RETENTION_SECONDS = 7 * 24 * 3600
FOLDER_MODE = 0o700
FILE_MODE = 0o600
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
PARENT_SESSION_ENV = "HEI5ENBUG_PARENT_SESSION"
CALLER_ENV = "HEI5ENBUG_WORK_BOARD_CALL"
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def session_id(environ: Mapping[str, str] | None = None) -> str | None:
    """The Claude Code session id: the environment's own, else the session part of an inherited `claude:` parent session."""
    environ = os.environ if environ is None else environ
    found = environ.get(SESSION_ENV) or ""
    if not found:
        kind, _, rest = (environ.get(PARENT_SESSION_ENV) or "").partition(":")
        found = rest if kind == "claude" else ""
    return found if SESSION_ID.fullmatch(found) else None


def jobs_folder(session: str, environ: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if environ is None else environ
    state = environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "hei5enbug-agent-setup" / "jobs" / session


def assignment_purpose(path: str, fallback: str, label: str | None = None) -> str:
    first = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not first:
                    first = stripped
                if line.startswith("Task ") and ":" in line:
                    title, sentence = line.strip().split(":", 1)
                    first_sentence = re.split(r"(?<=[.!?])\s+", sentence.strip(), maxsplit=1)[0]
                    return f"{title}: {first_sentence}".rstrip()[:PURPOSE_LIMIT]
                if line.startswith("Task "):
                    return stripped[:PURPOSE_LIMIT]
    except OSError:
        pass
    return ((label or "").strip() or first or fallback)[:PURPOSE_LIMIT]


def timestamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JobStatus:
    """One job's status file. A job without a session id, or whose folder cannot be written, does nothing."""

    def __init__(
        self, kind: str, role: str, model: str, effort: str, purpose: str, total: int | None = None, done: int = 0,
        environ: Mapping[str, str] | None = None, clock: Callable[[], float] = time.time, *, assignment: str | None = None,
    ) -> None:
        environ = os.environ if environ is None else environ
        self.session = session_id(environ)
        self.folder = jobs_folder(self.session, environ) if self.session else None
        self.clock = clock
        self.lock = threading.Lock()
        self.record = {
            "version": 1, "job_id": uuid.uuid4().hex, "kind": kind, "role": role, "model": model, "effort": effort,
            "purpose": purpose[:PURPOSE_LIMIT], "pid": os.getpid(), "started_at": timestamp(clock()),
            "updated_at": timestamp(clock()), "state": STATE_RUNNING, "last_line": "",
            "progress": None if total is None else {"done": done, "total": total}, "exit": None, "error": None, "ended_at": None,
        }
        if assignment is not None:
            self.record.update(assignment=os.path.abspath(assignment), retry_count=0)
        caller = environ.get(CALLER_ENV, "")
        if SESSION_ID.fullmatch(caller):
            self.record["caller_tool_use_id"] = caller
        self.started = False
        self.ended = False

    def start(self, *, queued: bool = False) -> None:
        if self.folder is None:
            return
        with self.lock:
            try:
                self.folder.mkdir(mode=FOLDER_MODE, parents=True, exist_ok=True)
                os.chmod(self.folder, FOLDER_MODE)
                self.prune()
            except OSError:
                self.folder = None
                return
            if "assignment" in self.record:
                self.record["retry_count"] = self.retry_count()
            self.started = True
            if queued:
                self.record["state"] = STATE_QUEUED
            self.write()

    def retry_count(self) -> int:
        latest = None
        latest_start = datetime.min.replace(tzinfo=timezone.utc)
        for path in self.folder.glob("*.json"):
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(previous, dict) or previous.get("kind") != self.record["kind"]:
                    continue
                matching = previous.get("assignment") == self.record["assignment"] or (
                    previous.get("role") == self.record["role"] and previous.get("purpose") == self.record["purpose"]
                )
                if not matching:
                    continue
                started = datetime.fromisoformat(previous["started_at"].replace("Z", "+00:00"))
                if started >= latest_start:
                    latest_start, latest = started, previous
            except (OSError, ValueError, AttributeError, KeyError, TypeError):
                continue
        if latest is None or latest.get("state") not in {STATE_FAILED, STATE_QUEUED} or latest.get("exit") in (None, 0):
            return 0
        retries = latest.get("retry_count", 0)
        return 1 + (max(0, retries) if isinstance(retries, int) else 0)

    def admit(self) -> None:
        if not self.started:
            self.start()
        else:
            with self.lock:
                self.record["state"] = STATE_RUNNING
                self.write()

    def line(self, text: str) -> None:
        """Record a line the job printed, unless it is blank."""
        last = text.strip()[:LAST_LINE_LIMIT]
        if self.folder is None or not last:
            return
        with self.lock:
            if not self.ended:
                self.record["last_line"] = last
                self.write()

    def advance(self, done: int, last_line: str | None = None) -> None:
        """Record the finished count of a job with progress, and optionally its last line."""
        if self.folder is None:
            return
        with self.lock:
            if self.ended or self.record["progress"] is None:
                return
            self.record["progress"]["done"] = done
            if last_line is not None:
                self.record["last_line"] = last_line[:LAST_LINE_LIMIT]
            self.write()

    def finish(self, exit_code: int, error: str | None, *, queued: bool = False) -> None:
        if not self.started:
            return
        with self.lock:
            if self.ended:
                return
            self.ended = True
            state = STATE_QUEUED if queued else STATE_DONE if exit_code == 0 else STATE_FAILED
            self.record.update(
                state=state, exit=exit_code, error=error,
                ended_at=timestamp(self.clock()),
            )
            self.write()

    def write(self) -> None:
        self.record["updated_at"] = timestamp(self.clock())
        target = self.folder / f"{self.record['job_id']}.json"
        temporary = target.with_name(f".{target.name}.tmp")
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(self.record, ensure_ascii=False))
            os.chmod(temporary, FILE_MODE)
            os.replace(temporary, target)
        except OSError:
            pass

    def prune(self) -> None:
        """Remove this session's job files that no write has touched for RETENTION_SECONDS."""
        cutoff = self.clock() - RETENTION_SECONDS
        for path in self.folder.glob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass
