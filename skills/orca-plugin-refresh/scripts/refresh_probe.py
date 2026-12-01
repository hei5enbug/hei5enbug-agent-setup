from __future__ import annotations

import hashlib
import json
import time
from typing import Callable

import refresh_claims as claims
from refresh_core import RefreshError, read_marker, save_json, state_root
from refresh_orca import Orca


PROBE_KEY = "x"
BACKSPACE = "\x7f"
PROBE_KEPT = "probe_kept_interrupted"
PROBE_UNJUDGED = "probe_interrupted_check_input"
PROBE_LEFT = "probe_character_left"
DRAFT_UNJUDGED = "input_line_unreadable"


def conversation(handle: str) -> str | None:
    marker = read_marker(handle) or {}
    path = marker.get("transcript_path")
    return digest(path) if marker.get("host") == "claude" and isinstance(path, str) and path else None


def settle(read: Callable[[], object], until: Callable[[object], bool], sleep: Callable[[float], None], seconds: float = 3.0) -> object:
    deadline = time.time() + seconds
    value = read()
    while not until(value) and time.time() < deadline:
        sleep(0.3)
        value = read()
    return value


def probe_position(draft: str, shown: object) -> int | None:
    """The offset at which `shown` is `draft` with one probe character inserted, else None."""
    if shown == PROBE_KEY:
        return 0
    if not isinstance(shown, str) or len(shown) != len(draft) + 1:
        return None
    return next((index for index in range(len(draft) + 1) if shown == draft[:index] + PROBE_KEY + draft[index:]), None)


def probe_location(draft: str, shown: object) -> int | None:
    """The offset of the probe character in `shown` when other input was added around it: `shown` still holds all of
    `draft`, and the one probe character sits in the added stretch; None when text was replaced or the character is
    not the only one of its kind there."""
    if not isinstance(shown, str):
        return None
    exact = probe_position(draft, shown)
    if exact is not None:
        return exact
    limit = min(len(draft), len(shown))
    head = next((index for index in range(limit) if draft[index] != shown[index]), limit)
    tail = next((index for index in range(limit - head) if draft[-1 - index] != shown[-1 - index]), limit - head)
    added = shown[head:len(shown) - tail]
    return head + added.index(PROBE_KEY) if head + tail == len(draft) and added.count(PROBE_KEY) == 1 else None


def claude_draft_state(orca: Orca, handle: str, draft: str, sleep: Callable[[float], None] = time.sleep,
                       trace: dict | None = None) -> str:
    """Tell typed text from Claude Code's ghost prompt suggestion; return `empty`, `text`, or `interrupted`.

    Orca reports both as `draft`. Typing one character replaces a suggestion but is inserted into typed text at the
    cursor, and one backspace removes it again. The backspace is sent only when the draft shows the probe's own
    character and nothing else changed, so input that arrives during the probe is never deleted. When the character
    stays on the line, `trace["probe_position"]` holds its 1-based position.
    """
    def interrupted(shown: object) -> str:
        position = probe_location(draft, shown)
        if clean_line(shown, before):
            clear_probe(handle)
            if trace is not None:
                trace["detail"] = PROBE_KEPT
        elif position is not None:
            record.update(position=position + 1, shown=digest(shown))
            save_json(probe_path(handle), record)
            if trace is not None:
                trace["probe_position"] = position + 1
        return "interrupted"

    if not claims.take(handle) or probe_record(handle):
        return "interrupted"
    before = digest(draft)
    origin = conversation(handle)
    record = {"before": before, "length": len(draft), "conversation": origin}
    save_json(probe_path(handle), record)
    try:
        orca.keys(handle, PROBE_KEY)
    except RefreshError as error:
        if error.code in claims.TRANSIENT or error.code == "input_not_accepted" or (
            error.code == "command_failed" and isinstance(error.__cause__, OSError)
        ):
            clear_probe(handle)
        return "interrupted"
    try:
        probed = settle(lambda: orca.draft(handle), lambda value: value != draft, sleep)
    except RefreshError:
        return "interrupted"
    if conversation(handle) != origin:
        return "interrupted"
    position = probe_position(draft, probed)
    if probed == draft or position is None:
        return interrupted(probed)
    record.update(position=position + 1, shown=digest(probed))
    save_json(probe_path(handle), record)
    try:
        orca.keys(handle, BACKSPACE)
        wait = 3.0
    except RefreshError:
        wait = 0.0
    try:
        restored = settle(lambda: orca.draft(handle), lambda value: value == draft, sleep, wait)
    except RefreshError:
        return "interrupted"
    if restored != draft:
        return interrupted(restored)
    clear_probe(handle)
    return "empty" if probed == PROBE_KEY else "text"


def digest(draft: str) -> str:
    """What an interrupted probe remembers of the draft it started from, so the text itself is never kept."""
    return hashlib.sha256(draft.encode("utf-8")).hexdigest()


def clean_line(shown: object, before: str) -> bool:
    """True when the line holds no probe character of the script's: it is empty, is the draft the probe started from,
    or contains no probe character at all."""
    return isinstance(shown, str) and (PROBE_KEY not in shown or digest(shown) == before)


def probe_path(handle: str):
    return state_root() / "probes" / (digest(handle) + ".json")


def probe_record(handle: str) -> dict:
    """Read the pending probe across helper handoffs and later applies."""
    try:
        record = json.loads(probe_path(handle).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return record


def clear_probe(handle: str) -> None:
    probe_path(handle).unlink(missing_ok=True)


def has_pending_probe(entry: dict) -> bool:
    return entry.get("host") == "claude" and bool(entry.get("probe_before") or probe_record(entry["handle"]))


def finish_recovery(entry: dict) -> None:
    clear_probe(entry["handle"])
    for key in ("probe_before", "probe_position", "draft_seen"):
        entry.pop(key, None)


def recover_probe(orca: Orca, entry: dict, shown: object, sleep: Callable[[float], None] = time.sleep) -> tuple[str | None, object, bool]:
    """Return the wait reason, current draft, and whether cleanup confirmed an empty input line."""
    handle = entry["handle"]
    record = probe_record(handle)
    before = record.get("before") or entry.get("probe_before")
    if before is None:
        return None, shown, False
    entry.pop("probe_position", None)
    if not isinstance(shown, str):
        return PROBE_UNJUDGED, shown, False
    if not claims.take(handle):
        return "session_claimed", shown, False
    record = probe_record(handle)
    before = record.get("before") or entry.get("probe_before")
    if before is None:
        return PROBE_KEPT, shown, False
    origin, current = record.get("conversation"), conversation(handle)
    if origin and current and current != origin:
        finish_recovery(entry)
        return PROBE_KEPT, shown, False
    cleaned = False
    if not clean_line(shown, before):
        if shown != PROBE_KEY:
            if digest(shown) == record.get("shown"):
                entry["probe_position"] = record["position"]
            elif len(shown) == record.get("length", len(shown) - 1) + 1:
                for offset, character in enumerate(shown):
                    if character == PROBE_KEY and digest(shown[:offset] + shown[offset + 1:]) == before:
                        entry["probe_position"] = offset + 1
                        break
            return PROBE_UNJUDGED, shown, False
        try:
            if not origin or orca.draft(handle) != PROBE_KEY or conversation(handle) != origin:
                return PROBE_UNJUDGED, shown, False
        except RefreshError:
            return PROBE_UNJUDGED, None, False
        try:
            orca.keys(handle, BACKSPACE)
            wait = 3.0
        except RefreshError:
            wait = 0.0
        try:
            shown = settle(lambda: orca.draft(handle), lambda value: clean_line(value, before), sleep, wait)
        except RefreshError:
            return PROBE_UNJUDGED, None, False
        if not clean_line(shown, before):
            if shown == PROBE_KEY:
                entry["probe_position"] = 1
            return PROBE_UNJUDGED, shown, False
        cleaned = not shown or digest(shown) == before
    finish_recovery(entry)
    return PROBE_KEPT, shown, cleaned


def expiry_status(entry: dict, status: str) -> str:
    if status == "deferred":
        return status
    if entry.get("detail") == PROBE_UNJUDGED and entry.get("probe_position"):
        entry["detail"] = PROBE_LEFT
    elif has_pending_probe(entry):
        entry["detail"] = PROBE_UNJUDGED
    return "failed" if entry.get("detail") in {PROBE_LEFT, PROBE_UNJUDGED, DRAFT_UNJUDGED} else status
