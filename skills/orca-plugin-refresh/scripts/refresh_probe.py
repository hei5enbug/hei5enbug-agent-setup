from __future__ import annotations

import hashlib
import time
from typing import Callable

from refresh_core import RefreshError
from refresh_orca import Orca


PROBE_KEY = "x"
BACKSPACE = "\x7f"
PROBE_KEPT = "probe_kept_interrupted"
PROBE_UNJUDGED = "probe_interrupted_check_input"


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
    def left(shown: object) -> str:
        position = probe_location(draft, shown)
        if trace is not None and position is not None and shown != draft:
            trace["probe_position"] = position + 1
        return "interrupted"

    orca.keys(handle, PROBE_KEY)
    try:
        probed = settle(lambda: orca.draft(handle), lambda value: value != draft, sleep)
    except RefreshError:
        return "interrupted"
    if probe_position(draft, probed) is None:
        return left(probed)
    try:
        orca.keys(handle, BACKSPACE)
        wait = 3.0
    except RefreshError:
        wait = 0.0
    try:
        restored = settle(lambda: orca.draft(handle), lambda value: value == draft, sleep, wait)
    except RefreshError:
        return left(probed)
    if restored != draft:
        return left(restored)
    return "empty" if probed == PROBE_KEY else "text"


def digest(draft: str) -> str:
    """What an interrupted probe remembers of the draft it started from, so the text itself is never kept."""
    return hashlib.sha256(draft.encode("utf-8")).hexdigest()


def clean_line(shown: object, before: str) -> bool:
    """True when the line holds no probe character of the script's: it is empty, is the draft the probe started from,
    or contains no probe character at all."""
    if not (isinstance(shown, str) and shown.strip()):
        return True
    return digest(shown) == before or PROBE_KEY not in shown


def pending_reason(entry: dict, before: str | None, shown: object) -> str | None:
    """The reason to keep waiting while an interrupted probe is pending, else None. The line is read again at every
    check: `probe_kept_interrupted` while it is clean, `probe_interrupted_check_input` while it is not."""
    if before is None:
        return None
    entry["probe_before"] = before
    return PROBE_KEPT if clean_line(shown, before) else PROBE_UNJUDGED


def after_interrupt(orca: Orca, entry: dict, draft: str, trace: dict) -> str:
    """The reason after a probe was interrupted. A probe character found on the line ends the session; otherwise the line
    is read at once and nothing more is typed until it is clean."""
    if "probe_position" in trace:
        entry["probe_position"] = trace["probe_position"]
        return "probe_interrupted"
    entry.pop("draft_seen", None)
    try:
        shown = orca.draft(entry["handle"])
    except RefreshError:
        entry["probe_before"] = digest(draft)
        return PROBE_UNJUDGED
    return pending_reason(entry, digest(draft), shown) or PROBE_UNJUDGED


def expiry_status(entry: dict, status: str) -> str:
    """The status a pending entry takes at a deadline: a line that could not be judged ends `failed`."""
    return "failed" if entry.get("detail") == PROBE_UNJUDGED and status != "deferred" else status
