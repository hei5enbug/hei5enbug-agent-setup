from __future__ import annotations

import json
import re
import time
from typing import Callable

from refresh_core import RefreshError, claude_session_id, parse_time, plugin_state_path, read_marker
from refresh_orca import Orca
from refresh_probe import digest
from refresh_process import ProcessOs, find_session_process

DRAFT_STABLE_SECONDS = 5.0
UNRESTORABLE_INPUT = re.compile(r"\[Pasted text #\d+|\[Image #\d+\]")


def restorable_text(draft: object) -> bool:
    """Only text the Orca CLI can type back verbatim: one line, no paste or image placeholder, and no leading `-`, which
    the CLI could read as an option."""
    return (isinstance(draft, str) and bool(draft.strip()) and "\n" not in draft and "\r" not in draft
            and not draft.startswith("-") and not UNRESTORABLE_INPUT.search(draft))


def recorded_draft(draft: object, handle: str, marker: dict | None = None, system: ProcessOs | None = None) -> str:
    if not isinstance(draft, str):
        return "unknown"
    if UNRESTORABLE_INPUT.search(draft) or "\n" in draft or "\r" in draft:
        return "text"
    marker = read_marker(handle) if marker is None else marker
    session_id = claude_session_id(marker) if (marker or {}).get("host") == "claude" else None
    if session_id is None:
        return "unknown"
    path = plugin_state_path() / "composer" / f"{session_id}.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("session_id") != session_id:
            return "unknown"
        written = parse_time(record.get("written_at"))
        length = record.get("typed_length")
        if written is None or type(length) is not int or length < 0:
            return "unknown"
        os_calls = system or ProcessOs()
        process = find_session_process(handle, os_calls)
        started = os_calls.started_at(process.pid) if process is not None else None
    except (OSError, ValueError, OverflowError, RefreshError):
        return "unknown"
    if started is None or written <= started:
        return "unknown"
    fingerprint = digest(draft)
    # An old suggestion hash can match real input after a failed record update.
    if not draft and length == 0 and record.get("typed_sha256") == fingerprint:
        return "empty"
    if length > 0 and fingerprint == record.get("typed_sha256"):
        return "text"
    return "unknown"


def read_claude_draft(orca: Orca, handle: str, sleep: Callable[[float], None] = time.sleep, *,
                      marker: dict | None = None, system: ProcessOs | None = None) -> str:
    """Judge the input with two read-only samples at most."""
    for attempt in range(2):
        if attempt:
            sleep(DRAFT_STABLE_SECONDS)
        try:
            draft = orca.draft(handle)
        except RefreshError:
            continue
        verdict = recorded_draft(draft, handle, marker, system)
        if verdict != "unknown":
            return verdict
    return "unknown"
