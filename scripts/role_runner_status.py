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
STATE_DONE = "done"
STATE_FAILED = "failed"
PURPOSE_LIMIT = 120
LAST_LINE_LIMIT = 200
RETENTION_SECONDS = 7 * 24 * 3600
FOLDER_MODE = 0o700
FILE_MODE = 0o600
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
PARENT_SESSION_ENV = "HEI5ENBUG_PARENT_SESSION"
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


def assignment_purpose(path: str, fallback: str) -> str:
    """The first non-empty line of an assignment file, at most PURPOSE_LIMIT characters, else the fallback."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.strip():
                    return line.strip()[:PURPOSE_LIMIT]
    except OSError:
        pass
    return fallback[:PURPOSE_LIMIT]


def timestamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class JobStatus:
    """One job's status file. A job without a session id, or whose folder cannot be written, does nothing."""

    def __init__(
        self, kind: str, role: str, model: str, effort: str, purpose: str, total: int | None = None, done: int = 0,
        environ: Mapping[str, str] | None = None, clock: Callable[[], float] = time.time,
    ) -> None:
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
        self.ended = False

    def start(self) -> None:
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

    def finish(self, exit_code: int, error: str | None) -> None:
        """Mark the job done on exit 0, else failed with the error text; a second call changes nothing."""
        if self.folder is None:
            return
        with self.lock:
            if self.ended:
                return
            self.ended = True
            self.record.update(
                state=STATE_DONE if exit_code == 0 else STATE_FAILED, exit=exit_code, error=error,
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
