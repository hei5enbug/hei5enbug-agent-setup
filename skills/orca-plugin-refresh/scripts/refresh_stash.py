"""Set a Claude Code session's typed input aside with Ctrl+S while a host command runs.

Claude Code 2.1.354 stashes the input on Ctrl+S and gives it back by itself on the next submit, which the host command
is. Its stash holds one entry, so a stash the user made could be lost; the composer record's `stash_possible` says
whether input emptied without a submit since the last one, and only a record that rules a stash out allows this path.
"""

from __future__ import annotations

import time
from typing import Callable

from refresh_composer_record import read_composer_record
from refresh_core import RefreshError, parse_time
from refresh_orca import Orca
from refresh_probe import settle

STASH_KEY = "\x13"
STASH_SETTLE_SECONDS = 3.0
STASH_RESTORE_SECONDS = 120.0


def stash_safe(handle: str, marker: dict | None = None) -> bool:
    """True only when a current composer record of the session states that no stash holds text."""
    record = read_composer_record(handle, marker)
    return record is not None and record.get("stash_possible") is False


def stash_wanted(entry: dict) -> bool:
    """True for a Claude Code entry whose typed input can go to the stash: no input is held another way, Ctrl+S has not
    failed before, and the composer record rules out a stash of the user's."""
    return (entry["host"] == "claude" and not entry.get("input_held") and not entry.get("stash_unavailable")
            and stash_safe(entry["handle"]))


def stash_cleared(orca: Orca, handle: str, sent_at: float, sleep: Callable[[float], None] = time.sleep) -> tuple[bool, object]:
    """(True, draft) once the line is blank or a composer record written after the key reports nothing typed."""
    def reading() -> tuple[object, bool]:
        record = read_composer_record(handle)
        written = parse_time((record or {}).get("written_at")) or 0.0
        return orca.draft(handle), bool(record) and written >= sent_at and record["typed_length"] == 0

    draft, recorded = settle(reading, lambda value: value[0] == "" or value[1], sleep, STASH_SETTLE_SECONDS)
    return draft == "" or recorded, draft


def stash_input(orca: Orca, entry: dict, sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Stash the entry's observed input. None when the line is now empty; otherwise the reason the entry waits or ends."""
    handle, text = entry["handle"], entry.get("observed_draft")
    if not (isinstance(text, str) and text.strip()):
        return "input_unknown"
    sent_at = time.time()
    orca.keys(handle, STASH_KEY)
    try:
        empty, remaining = stash_cleared(orca, handle, sent_at, sleep)
    except RefreshError:
        empty, remaining = False, None
    if empty:
        entry["input_stashed"] = text
        entry["observed_draft"] = remaining if isinstance(remaining, str) else ""
        return None
    if remaining == text:
        # The key changed nothing, as when the user unbound Ctrl+S: keep the input and use the other paths.
        entry["stash_unavailable"] = True
        return "input_stash_unavailable"
    entry.update(status="failed", detail="input_stash_unconfirmed", actions=[], input_stashed=text)
    return "input_stash_unconfirmed"


def confirm_stash(orca: Orca, entry: dict) -> bool:
    """After the entry's last action, check that Claude Code gave the stashed input back; True while still waiting."""
    text = entry.get("input_stashed")
    if text is None or entry["status"] in ("pending", "sent"):
        return False
    started = entry.setdefault("stash_check_started", time.time())
    try:
        draft = orca.draft(entry["handle"])
    except RefreshError:
        draft = None
    if draft == text:
        for key in ("input_stashed", "stash_check_started"):
            entry.pop(key, None)
        entry["input"] = "restored"
        return False
    if time.time() < started + STASH_RESTORE_SECONDS:
        return True
    for key in ("input_stashed", "stash_check_started"):
        entry.pop(key, None)
    entry.update(input="stashed", note="press_ctrl_s_on_empty_input_to_restore")
    if entry["status"] != "failed":
        entry.update(status="failed", detail="input_stash_restore_unconfirmed")
    return False
