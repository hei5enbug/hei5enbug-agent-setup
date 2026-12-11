from __future__ import annotations

import re
import time
from typing import Callable

from refresh_composer_record import read_composer_record
from refresh_core import RefreshError
from refresh_orca import Orca
from refresh_probe import digest
from refresh_process import ProcessOs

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
    record = read_composer_record(handle, marker, system or ProcessOs())
    if record is None:
        return "unknown"
    length = record["typed_length"]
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
