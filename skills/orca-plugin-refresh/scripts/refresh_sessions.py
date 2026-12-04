from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Callable, Sequence

import refresh_claims as claims
from refresh_core import (FOLLOW_UP_SECONDS, HANDLE, RefreshError, claude_session_id, parse_time, plugin_state_path,
                          read_marker, run_path, save_json)
from refresh_codex_session import replaced_before_start
from refresh_dialog import answer_compact_dialog, dialog_open
from refresh_host_record import COMMAND_RECORD_PREFIXES, TRANSCRIPT_TAIL_BYTES, background_pending, record_state
from refresh_orca import Orca
from refresh_probe import (
    BACKSPACE, DRAFT_UNJUDGED, PROBE_KEPT, PROBE_UNJUDGED, claude_draft_state, digest, expiry_status, has_pending_probe,
    probe_record, recover_probe, settle,
)
from refresh_outcome import (
    CLAUDE_COMPACT_ERROR, CLAUDE_COMPACTED, CLAUDE_NOTHING_TO_COMPACT, CODEX_COMPACTED, COMMANDS, RELOAD_DONE, RELOAD_REFUSED, claude_has_prompts,
    last_item_is,
    result_counts, transcript_outcome, transcript_records, transcript_size,
)
from refresh_process import ProcessOs, find_session_process, session_process_present, session_release
from refresh_reload import judge_reload, reload_may_need_force, screen_report
from refresh_session_rules import agent_host, compact_reason, leftover_of, typed_length
from refresh_screen import input_state, codex_fresh, screen_host


CLEAR_TIMEOUT = 60.0
DRAFT_STABLE_SECONDS = 5.0
SCREEN_REREADS = 2
SCREEN_REREAD_SECONDS = 0.5
CLEAR_SETTLE_SECONDS = 3.0
TYPE_CONFIRM_SECONDS = 3.0
DELETE_KEY = "\x1b[3~"
CLEAR_MARGIN = 8
CLEAR_ROUNDS = 3
RESTORE_WAIT_SECONDS = 120.0
UNRESTORABLE_INPUT = re.compile(r"\[Pasted text #\d+|\[Image #\d+\]")
HELD_INPUT: dict[str, str] = {}
POLL_SECONDS = 2.0
FINAL_STATUSES = frozenset({"done", "skipped", "failed"})
OPEN_STATUSES = frozenset({"pending", "sent", "restoring"})
RELOAD_TIMEOUT = 45.0
COMPACT_TIMEOUT = 300.0


def marker_host(terminal: dict) -> str | None:
    """The host this plugin's session marker names for a terminal that Orca recorded no agentIdentity for."""
    handle = terminal.get("handle")
    if terminal.get("agentIdentity") or not isinstance(handle, str):
        return None
    host = (read_marker(handle) or {}).get("host")
    return host if host in ("claude", "codex") else None


def terminal_host(orca: Orca, terminal: dict, sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Orca's agentIdentity, or, when Orca recorded none, the marker's host while that host's composer still ends the
    screen. A marker outlives the session, so a shell left in the terminal never matches. A screen that names no host is
    read again, and then the terminal's own process decides; a screen that names another host never matches."""
    host = marker_host(terminal)
    if host is None:
        return agent_host(terminal)
    for attempt in range(SCREEN_REREADS + 1):
        try:
            lines, _ = orca.screen(terminal["handle"])
        except RefreshError:
            return None
        seen = screen_host(lines)
        if seen is not None:
            return host if seen == host else None
        if attempt < SCREEN_REREADS:
            sleep(SCREEN_REREAD_SECONDS)
    return host if host == "claude" and session_process_present(terminal["handle"]) else None


def host_record(entry: dict, actions: list[str] | None = None) -> str | None:
    """`idle`, `busy`, or `owing` from the host's own turn record named by the session marker; None when it cannot decide.

    A Claude Code turn that ended while a background task, subagent, or wakeup still owes a notification is judged by the
    next of `actions` (default: the entry's remaining ones). A reload keeps the process and its tasks, so it counts as `idle`;
    a compaction or clear is `owing`, which Orca's idle signal never overrides, unless the entry carries the user's
    `compact_while_owing` answer for a compaction; with no action it is undecided.
    """
    verdict = record_state(entry["host"], (read_marker(entry["handle"]) or {}).get("transcript_path"), detailed=True)
    if verdict != "owing":
        return verdict
    remaining = entry.get("actions") if actions is None else actions
    if entry["host"] != "claude" or not remaining:
        return None
    return "idle" if remaining[0] == "reload" or (remaining[0] == "compact" and entry.get("compact_while_owing")) else "owing"


def plan_sessions(orca: Orca, state: dict, mode: str, only: Sequence[str]) -> list[dict]:
    initiator = os.environ.get("ORCA_TERMINAL_HANDLE")
    sessions: list[dict] = []
    for terminal in orca.terminals():
        host = terminal_host(orca, terminal)
        handle = terminal.get("handle")
        if host is None or not isinstance(handle, str) or not HANDLE.fullmatch(handle):
            continue
        if only and handle not in only:
            continue
        target = state["hosts"].get(host, {})
        entry = {
            "handle": handle,
            "host": host,
            "title": terminal.get("title"),
            "worktree": terminal.get("worktreePath"),
            "initiator": handle == initiator,
            "orphaned": terminal.get("orphaned") is True,
            "screen_identified": marker_host(terminal) is not None,
            "actions": [],
            "status": "pending",
            "detail": None,
        }
        if host == "claude":
            entry.update(session_release(handle))
        if "error" in target:
            entry.update(status="blocked", detail=f"{host}_update_failed")
        else:
            if host == "claude":
                entry["actions"].append("reload")
            reason = compact_reason(host, read_marker(handle), target, mode)
            if reason:
                entry["actions"].append("compact")
                entry["compact_reason"] = reason
            if not entry["actions"]:
                entry.update(status="done", detail="already_current")
            entry["planned"] = list(entry["actions"])
            if host == "codex":
                replaced = replaced_before_start(handle, read_marker(handle), target)
                if replaced is not False:
                    entry.update(status="skipped", detail="codex_plugin_folder_replaced" if replaced else "codex_process_unavailable", actions=[])
        sessions.append(entry)
    return sessions


def terminal_gone(entry: dict, live: dict[str, dict]) -> bool:
    """True when the session's terminal left Orca's list or no longer runs the entry's agent host."""
    terminal = live.get(entry["handle"])
    return terminal is None or (marker_host(terminal) or agent_host(terminal)) != entry["host"]


def restorable_text(draft: object) -> bool:
    """Only text the Orca CLI can type back verbatim: one line, no paste or image placeholder, and no leading `-`, which
    the CLI could read as an option."""
    return (isinstance(draft, str) and bool(draft.strip()) and "\n" not in draft and "\r" not in draft
            and not draft.startswith("-") and not UNRESTORABLE_INPUT.search(draft))


def unsent_input(entry: dict, draft: object, lines: list[str]) -> tuple[str, list[str]]:
    entry["input_restorable"] = entry["host"] == "claude" and entry.get("typed_draft") == draft and restorable_text(draft)
    return "unsent_input", lines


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
    if length == 0 and record.get("typed_sha256") == digest("") and (
        not draft.strip() or fingerprint == record.get("suggestion_sha256")
    ):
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


def input_ready(orca: Orca, entry: dict, known_text: bool = False, recovery_only: bool = False) -> tuple[str | None, list[str]]:
    """`known_text` lets a paste or image placeholder on the line count as typed text without the probe character, which a
    session that is about to be asked about its input must not receive."""
    if orca.mail_pending(entry["handle"]):
        return "orchestration_mail_pending", []
    try:
        lines, draft = orca.screen(entry["handle"])
    except RefreshError:
        if entry["host"] != "claude":
            raise
        lines, draft = [], None
    entry.pop("probe_position", None)
    if entry["host"] == "claude" and dialog_open(lines):
        return "input_unknown", lines
    if entry.get("screen_identified") and screen_host(lines) != entry["host"]:
        if entry["host"] == "claude" and not isinstance(draft, str):
            return DRAFT_UNJUDGED, lines
        return "input_unknown", lines
    wait, cleaned = None, False
    if entry["host"] == "claude":
        wait, draft, cleaned = recover_probe(orca, entry, draft)
        if wait not in (None, PROBE_KEPT):
            return wait, lines
        if not isinstance(draft, str):
            entry.pop("draft_seen", None)
            entry.pop("recovered_draft", None)
            return DRAFT_UNJUDGED, lines
        if recovery_only:
            if cleaned:
                entry["recovered_draft"] = draft
            return None, lines
        recovered = entry.pop("recovered_draft", None)
        cleaned = cleaned or recovered == draft
    entry["observed_draft"] = draft if isinstance(draft, str) else None
    if cleaned:
        return None, lines
    if entry["host"] == "claude":
        verdict = recorded_draft(draft, entry["handle"])
        if verdict == "empty":
            return None, lines
        if verdict == "text":
            entry["typed_draft"] = draft
            return unsent_input(entry, draft, lines)
    if not (isinstance(draft, str) and draft.strip()):
        state = input_state(entry["host"], lines)
        return (None if state == "empty" else (unsent_input(entry, None, lines)[0] if state == "text" else "input_unknown")), lines
    if entry["host"] != "claude" or entry.get("typed_draft") == draft:
        return unsent_input(entry, draft, lines)
    if (known_text or entry.get("keep_unrestorable_input")) and UNRESTORABLE_INPUT.search(draft):
        entry["typed_draft"] = draft
        return unsent_input(entry, draft, lines)
    if entry.get("detail") == PROBE_KEPT:
        wait = PROBE_KEPT
    seen = entry.get("draft_seen")
    if not seen or seen[0] != draft:
        entry["draft_seen"] = (draft, time.time())
        return wait or "input_settling", lines
    if time.time() - seen[1] < DRAFT_STABLE_SECONDS:
        return wait or "input_settling", lines
    if not claims.take(entry["handle"]):
        return "session_claimed", lines
    trace: dict = {}
    verdict = claude_draft_state(orca, entry["handle"], draft, trace=trace)
    if verdict == "interrupted":
        entry.pop("draft_seen", None)
        if "probe_position" in trace:
            entry["probe_position"] = trace["probe_position"]
        return trace.get("detail", PROBE_UNJUDGED), lines
    if verdict == "text":
        entry["typed_draft"] = draft
        return unsent_input(entry, draft, lines)
    return None, lines


def terminal_block(entry: dict, live: dict[str, dict]) -> str | None:
    if terminal_gone(entry, live):
        return "terminal_gone"
    terminal = live[entry["handle"]]
    if terminal.get("connected") is not True or terminal.get("writable") is not True:
        return "terminal_orphaned" if terminal.get("orphaned") is True else "terminal_unavailable"
    if claims.holder(entry["handle"]):
        return "session_claimed"
    return None


def ready(orca: Orca, entry: dict, live: dict[str, dict]) -> tuple[str | None, list[str]]:
    """Return (None, screen) when a command can be sent safely, otherwise the reason to wait.

    The host's own turn record decides first; Orca's idle signal decides only when the record cannot.
    """
    blocked = terminal_block(entry, live)
    if blocked:
        return blocked, []
    record = host_record(entry)
    entry["turn_record"] = record
    blocked = None
    if record == "owing":
        blocked = "background_task"
    elif record == "busy" or (record is None and not orca.idle(entry["handle"])):
        blocked = "busy"
    if blocked:
        if has_pending_probe(entry):
            reason, lines = input_ready(orca, entry, recovery_only=True)
            if reason:
                return reason, lines
            if blocked != "busy" or not queue_mode(entry):
                entry.pop("recovered_draft", None)
        return blocked, []
    reason, lines = input_ready(orca, entry)
    if reason in (None, "unsent_input"):
        entry["ready_signal"] = "host_record" if record == "idle" else "tui_idle"
    return reason, lines


def line_empty(orca: Orca, handle: str, probed: dict | None = None, sleep: Callable[[float], None] = time.sleep) -> tuple[bool, object]:
    """(True, ghost suggestion or None) when Claude Code's input line holds nothing typed, otherwise (False, its draft).

    An empty or ghost-only draft counts only while the composer on screen reads as empty too.
    """
    try:
        draft = settle(lambda: orca.draft(handle), lambda value: not (isinstance(value, str) and value.strip()), sleep, CLEAR_SETTLE_SECONDS)
        wait, draft, cleaned = recover_probe(orca, {"handle": handle}, draft, sleep)
        if wait not in (None, PROBE_KEPT) or not isinstance(draft, str):
            return False, draft
        if cleaned:
            return True, draft
        ghost = draft if isinstance(draft, str) and draft.strip() else None
        if ghost is not None:
            verdict = recorded_draft(ghost, handle)
            if verdict == "text":
                return False, ghost
            if verdict == "empty":
                lines, latest = orca.screen(handle)
                return latest == ghost and screen_host(lines) == "claude" and not dialog_open(lines), latest
            verdict = probed.get(ghost) if probed is not None else None
            if verdict is None:
                verdict = claude_draft_state(orca, handle, ghost, sleep)
                if probed is not None and verdict != "interrupted":
                    probed[ghost] = verdict
            if verdict != "empty":
                return False, ghost
        shown = settle(lambda: input_state("claude", orca.screen(handle)[0]), lambda value: value == "empty", sleep, CLEAR_SETTLE_SECONDS)
    except RefreshError:
        return False, None
    return shown == "empty", draft


def held_input_path(entry: dict) -> Path | None:
    run_id = entry.get("held_input_run")
    handle = entry.get("handle")
    if run_id and isinstance(handle, str) and HANDLE.fullmatch(handle):
        return run_path(run_id).with_suffix(".drafts") / f"{handle}.json"
    return None


def defer_held(entry: dict, run_id: str) -> None:
    entry["held_input_run"] = run_id
    save_json(held_input_path(entry), {"text": HELD_INPUT[entry["handle"]]})
    HELD_INPUT.pop(entry["handle"])
    entry.update(status="deferred", detail="input_restore_pending")


def drop_held(entry: dict) -> None:
    path = held_input_path(entry)
    if path is not None:
        path.unlink(missing_ok=True)
        entry.pop("held_input_run")
    HELD_INPUT.pop(entry["handle"], None)
    entry.pop("line_probes", None)
    entry["input_held"] = False


def read_line(orca: Orca, handle: str) -> object:
    """The input line's draft once it is blank or has stopped changing for CLEAR_SETTLE_SECONDS."""
    return settle(lambda: orca.draft(handle), lambda value: not (isinstance(value, str) and value.strip()), time.sleep, CLEAR_SETTLE_SECONDS)


def complete_line(orca: Orca, handle: str, text: str, line: str) -> bool:
    """Type back the part of `text` missing around `line` and report whether the draft now equals `text`."""
    missing = text[len(line):] if text.startswith(line) else text[: len(text) - len(line)]
    if missing.startswith("-"):
        for character in missing:
            orca.keys(handle, character)
    elif missing:
        orca.keys(handle, missing)
    return settle(lambda: orca.draft(handle), lambda value: value == text, time.sleep, TYPE_CONFIRM_SECONDS) == text


def recover_clear(orca: Orca, entry: dict, text: str, line: object) -> bool:
    """End an entry whose clear left `line`: complete it when it is a piece of the text, otherwise keep holding it."""
    if not leftover_of(text, line):
        entry.update(status="failed", detail="input_clear_failed")
        return True
    restored = complete_line(orca, entry["handle"], text, line)
    drop_held(entry)
    if restored:
        entry.update(status="skipped", detail="input_clear_failed", input="restored", actions=[])
    else:
        entry.update(status="failed", detail="input_restore_unconfirmed")
    return True


def input_cleared(orca: Orca, entry: dict) -> tuple[bool, object]:
    """(True, ghost suggestion or None) when the host's input line holds nothing typed."""
    if entry["host"] == "codex":
        state = settle(lambda: input_state("codex", orca.screen(entry["handle"])[0]), lambda value: value == "empty", time.sleep, CLEAR_SETTLE_SECONDS)
        return state == "empty", None
    return line_empty(orca, entry["handle"])


def clear_input(orca: Orca, entry: dict, lines: Sequence[str]) -> bool:
    """Delete input that cannot be restored exactly, without keeping it; False when the line stayed non-empty."""
    handle = entry["handle"]
    for attempt in range(CLEAR_ROUNDS):
        count = typed_length(entry, lines) + CLEAR_MARGIN
        for _ in range(count):
            orca.keys(handle, BACKSPACE)
        if attempt:
            for _ in range(count):
                orca.keys(handle, DELETE_KEY)
        empty, remaining = input_cleared(orca, entry)
        entry["observed_draft"] = remaining if isinstance(remaining, str) else None
        if empty:
            for key in ("typed_draft", "draft_seen"):
                entry.pop(key, None)
            entry["input"] = "cleared"
            return True
        if entry["host"] == "claude":
            pending = probe_record(handle)
            if pending or not isinstance(remaining, str):
                entry["detail"] = PROBE_UNJUDGED if pending else DRAFT_UNJUDGED
                return False
        lines = orca.screen(handle)[0]
    for key in ("observed_draft", "typed_draft", "draft_seen"):
        entry.pop(key, None)
    entry.update(status="skipped", detail="input_clear_failed", input="clear_failed", actions=[])
    return False


def hold_input(orca: Orca, entry: dict) -> bool:
    """Keep the entry's typed draft in memory and clear the line; True when the entry ended instead of being cleared."""
    handle, text = entry["handle"], entry["observed_draft"]
    HELD_INPUT[handle] = text
    entry["input_held"] = True
    try:
        for _ in text:
            orca.keys(handle, BACKSPACE)
    except RefreshError:
        try:
            line = read_line(orca, handle)
        except RefreshError:
            line = None
        return recover_clear(orca, entry, text, line)
    try:
        remaining = read_line(orca, handle)
    except RefreshError:
        remaining = None
    if isinstance(remaining, str) and not (leftover_of(text, remaining) and remaining != text):
        empty, remaining = line_empty(orca, handle)
        if empty:
            entry["observed_draft"] = remaining
            return False
    return recover_clear(orca, entry, text, remaining)


def fail_restore(entry: dict, detail: str) -> None:
    if has_pending_probe(entry):
        entry.update(status="pending", detail=PROBE_UNJUDGED, probe_cleanup_failure=detail)
    else:
        entry.update(status="failed", detail=detail)


def release_held(orca: Orca, entry: dict, live: dict[str, dict] | None = None) -> bool:
    """Give a cleared draft back once the entry has no action left; True while the entry still holds input."""
    if not entry.get("input_held") or entry["status"] in ("pending", "sent"):
        return False
    if live is not None and terminal_gone(entry, live):
        drop_held(entry)
        entry.update(status="failed", detail="input_restore_unconfirmed")
        return True
    if entry["status"] != "restoring":
        entry["outcome"] = (entry["status"], entry.get("detail"))
        entry.update(status="restoring", restore_started=time.time())
    handle = entry["handle"]
    path = held_input_path(entry)
    restore_deadline = entry["restore_started"] + RESTORE_WAIT_SECONDS
    deadline = max(entry.get("deadline", entry["restore_started"] + FOLLOW_UP_SECONDS), restore_deadline)
    if path is not None and handle not in HELD_INPUT:
        try:
            if claims.take(handle):
                HELD_INPUT[handle] = json.loads(path.read_text(encoding="utf-8"))["text"]
        except (RefreshError, OSError, ValueError, KeyError):
            pass
        if handle not in HELD_INPUT:
            if time.time() >= deadline:
                entry["input_held"] = False
                fail_restore(entry, "input_restore_unconfirmed")
            return True
    text = HELD_INPUT.get(handle)
    failure = "input_not_restored_line_in_use"
    try:
        blocked = dialog_open(orca.screen(handle)[0])
    except RefreshError:
        blocked = False
    if blocked:
        drop_held(entry)
        entry["input"] = "cleared"
        fail_restore(entry, "compact_dialog_open")
        return True
    if time.time() < restore_deadline and orca.mail_pending(handle):
        return True
    try:
        try:
            line = read_line(orca, handle)
        except RefreshError:
            line = None
        wait, line, cleaned = recover_probe(orca, entry, line)
        if wait not in (None, PROBE_KEPT) or not isinstance(line, str):
            if time.time() < deadline:
                return True
            empty, failure = False, "input_restore_unconfirmed"
        elif text is not None and line == text:
            empty = True
        elif not cleaned and text is not None and leftover_of(text, line):
            failure = "input_restore_unconfirmed"
            empty = complete_line(orca, handle, text, line)
        else:
            empty, observed = (True, line) if cleaned else line_empty(orca, handle, entry.setdefault("line_probes", {}))
            if not empty:
                if not isinstance(observed, str) or has_pending_probe(entry):
                    if time.time() < deadline:
                        return True
                    failure = "input_restore_unconfirmed"
                elif time.time() < restore_deadline:
                    return True
            if empty:
                failure = "input_restore_unconfirmed"
                if text is None:
                    empty = False
                else:
                    orca.keys(handle, text)
                    empty = settle(lambda: orca.draft(handle), lambda value: value == text, time.sleep, TYPE_CONFIRM_SECONDS) == text
    except RefreshError:
        empty, failure = False, "input_restore_unconfirmed"
    drop_held(entry)
    if empty:
        status, detail = entry.pop("outcome")
        entry.update(status=status, detail=detail, input="restored")
    else:
        fail_restore(entry, failure)
    return True


def newer_marker(entry: dict, marker: dict | None, target: dict) -> bool:
    """True only for a marker rewritten after the command was sent that carries the target instructions."""
    if not marker or marker == entry.get("marker_snapshot") or marker.get("digest") != target.get("digest"):
        return False
    written = parse_time(marker.get("written_at"))
    return bool(written and written >= entry["marker_before"])


def verify(orca: Orca, entry: dict, target: dict) -> str | None:
    """Return `done`, `nothing_to_compact`, `failed:<code>`, or None while still waiting."""
    action = entry["actions"][0]
    elapsed = time.time() - entry["sent_at"]
    marker = read_marker(entry["handle"])
    records = transcript_records(entry.get("transcript"), entry.get("transcript_offset", 0))
    from_transcript = transcript_outcome(entry["host"], action, records, entry)
    if from_transcript:
        if entry["host"] == "codex":
            entry["note"] = "instructions_load_on_next_turn"
        return from_transcript
    if action == "clear":
        if newer_marker(entry, marker, target):
            entry["note"] = "empty_session_cleared"
            return "done"
        return "failed:clear_unconfirmed" if elapsed > CLEAR_TIMEOUT else None
    lines, _ = orca.screen(entry["handle"])
    if action == "compact" and entry["host"] == "claude":
        if elapsed > COMPACT_TIMEOUT and dialog_open(lines):
            return "failed:compact_dialog_open"
        dialog = answer_compact_dialog(orca, entry, lines)
        if dialog != "none":
            return None if dialog == "wait" else dialog
    grew = {name: count > entry["before"].get(name, 0) for name, count in result_counts(lines).items()}
    before_lines = entry.get("before_lines", [])
    if action == "reload":
        if grew["refused"] or (last_item_is(lines, "/reload-plugins", RELOAD_REFUSED) and not last_item_is(before_lines, "/reload-plugins", RELOAD_REFUSED)):
            return "failed:reload_needs_force"
        if grew["reloaded"] or (last_item_is(lines, "/reload-plugins", RELOAD_DONE) and not last_item_is(before_lines, "/reload-plugins", RELOAD_DONE)):
            return judge_reload(entry, screen_report(lines))
        return "failed:reload_unconfirmed" if elapsed > RELOAD_TIMEOUT else None
    if entry["host"] == "claude":
        if newer_marker(entry, marker, target):
            return "done"
        if grew["nothing_to_compact"]:
            return "nothing_to_compact"
        if grew["claude_compacted"]:
            entry.setdefault("compacted_at", time.time())
            if time.time() - entry["compacted_at"] > 30:
                return "failed:instructions_unconfirmed"
    elif grew["codex_compacted"]:
        entry["note"] = "instructions_load_on_next_turn"
        return "done"
    return "failed:compact_unconfirmed" if elapsed > COMPACT_TIMEOUT else None


def finish(entry: dict, outcome: str) -> None:
    finished = entry["actions"][0]
    entry.setdefault("completed", []).append(finished if outcome == "done" else f"{finished}:{outcome[7:]}")
    if outcome != "done":
        entry.update(status="failed", detail=outcome[7:])
        return
    entry["actions"].pop(0)
    entry.update(status="pending" if entry["actions"] else "done", detail=None if entry["actions"] else "applied")


def compaction_refused(entry: dict) -> None:
    """End an entry whose compaction Claude Code refused for a session with prompts: the reload is confirmed and the
    instructions arrive at the next compaction."""
    entry.setdefault("completed", []).append("compact:nothing_to_compact")
    entry.update(status="done", detail="applied", actions=[], note="instructions_on_next_compaction")


def ask(entry: dict, reason: str) -> None:
    """End the entry's pass without typing: the user decides whether applying now could disturb the session."""
    path = (read_marker(entry["handle"]) or {}).get("transcript_path")
    entry.pop("turn_unreadable", None)
    entry.update(status="awaiting_answer", detail=reason, ask=reason, background=background_pending(path), asked_transcript=path)


def queue_mode(entry: dict) -> bool:
    return bool(entry.get("queueable")) and entry["host"] == "claude" and "clear" not in entry["actions"]


def asked(orca: Orca, entry: dict, reason: str, lines: list[str]) -> tuple[str, list[str]]:
    """`ask`, after marking a draft that cannot be typed back exactly so that a later `wait` never clears it."""
    try:
        draft = orca.draft(entry["handle"])
    except RefreshError:
        draft = None
    entry["input_unrestorable"] = isinstance(draft, str) and bool(draft.strip()) and not restorable_text(draft)
    ask(entry, reason)
    return "awaiting_answer", lines


def queue_gate(orca: Orca, entry: dict, target: dict) -> tuple[str | None, list[str]]:
    """The checks before commands are typed into a Claude Code session whose turn is in progress: a reason to wait or,
    after the entry became `awaiting_answer`, `awaiting_answer`; None or `unsent_input` when the commands can be queued."""
    if entry.get("turn_record") != "busy":
        entry["turn_unreadable"] = True
        return "busy", []
    entry.pop("turn_unreadable", None)
    if "reload" in entry["actions"] and reload_may_need_force(target, read_marker(entry["handle"])):
        return asked(orca, entry, "reload_needs_force", [])
    try:
        reason, lines = input_ready(orca, entry, known_text=True)
    except RefreshError:
        return asked(orca, entry, "state_unreadable", [])
    if reason == "orchestration_mail_pending":
        return asked(orca, entry, reason, lines)
    if reason == "input_unknown":
        return asked(orca, entry, "dialog_open" if dialog_open(lines) else "state_unreadable", lines)
    if reason == "unsent_input" and not entry.get("input_restorable"):
        return asked(orca, entry, "input_not_restorable", lines)
    return reason, lines


def queue_clear(orca: Orca, entry: dict) -> bool:
    """True while no dialog is open and the input line holds nothing new, checked before each later queued command."""
    try:
        lines, draft = orca.screen(entry["handle"])
    except RefreshError:
        return False
    return not dialog_open(lines) and isinstance(draft, str) and (not draft or draft == entry.get("observed_draft"))


def send_queued(orca: Orca, entry: dict, marker: dict | None) -> None:
    """Type each action's command into a session whose turn is in progress, where Claude Code queues it, then give any
    held input back at once. A dialog or new input that appears between commands stops the typing; the commands not
    typed stay in `actions` for the ordinary path once the turn ends. The entry waits for the helper to confirm them."""
    entry["queue_transcript"] = (marker or {}).get("transcript_path")
    entry["queue_offset"] = transcript_size(entry["queue_transcript"])
    entry["queued_at"] = time.time()
    entry["queued"] = []
    for index, action in enumerate(entry["actions"]):
        if index and not queue_clear(orca, entry):
            break
        orca.send(entry["handle"], COMMANDS[action])
        entry["queued"].append(action)
    entry.update(status="deferred", detail="commands_queued")
    release_held(orca, entry)


def expire_entry(entry: dict, status: str) -> None:
    """End a pending entry at the deadline: a busy session whose turn state stayed unreadable is asked about, any other is `status`."""
    if entry.get("queueable") and entry.get("turn_unreadable"):
        ask(entry, "state_unreadable")
    else:
        entry.update(status=expiry_status(entry, status), detail=entry.get("detail") or "deadline_reached")


def step(orca: Orca, entry: dict, target: dict, live: dict[str, dict]) -> None:
    if entry["status"] == "sent":
        outcome = verify(orca, entry, target)
        if outcome is None:
            return
        if outcome == "nothing_to_compact":
            if claude_has_prompts((read_marker(entry["handle"]) or {}).get("transcript_path")):
                compaction_refused(entry)
            else:
                entry["actions"][0] = "clear"
                entry.update(status="pending", detail="empty_session_needs_clear")
            return
        finish(entry, outcome)
        return
    if entry["status"] != "pending":
        return
    if entry.get("probe_cleanup_failure"):
        reason = terminal_block(entry, live) or input_ready(orca, entry, recovery_only=True)[0]
        if reason:
            entry["detail"] = reason
        else:
            entry.update(status="failed", detail=entry.pop("probe_cleanup_failure"))
        return
    if not entry["actions"]:
        return
    reason, lines = ready(orca, entry, live)
    queue = reason == "busy" and queue_mode(entry)
    if queue:
        reason, lines = queue_gate(orca, entry, target)
        if reason == "awaiting_answer":
            return
    entry["detail"] = reason
    if reason in ("terminal_gone", "terminal_orphaned"):
        entry.update(status="skipped", actions=[])
        return
    if entry["host"] == "codex" and reason in (None, "busy"):
        screen = lines if reason is None else orca.screen(entry["handle"])[0]
        if codex_fresh(screen):
            entry.update(status="done", detail="fresh_session_loads_on_first_turn", actions=[])
            return
    typed = reason == "unsent_input" and entry.get("input_restorable") and not entry.get("input_held")
    cleared = reason == "unsent_input" and not typed
    if cleared and entry.get("input_held"):
        entry.update(status="skipped", detail="input_changed", actions=[])
        return
    if cleared and entry.get("keep_unrestorable_input"):
        entry["detail"] = "input_not_restorable"
        return
    if reason and not (typed or cleared):
        return
    if not claims.take(entry["handle"]):
        entry["detail"] = "session_claimed"
        return
    marker = read_marker(entry["handle"])
    if entry["actions"][0] == "clear" and claude_has_prompts((marker or {}).get("transcript_path")):
        compaction_refused(entry)
        return
    def moved() -> bool:
        if entry["host"] != "claude":
            return False
        try:
            draft = orca.draft(entry["handle"])
        except RefreshError:
            draft = None
        if not isinstance(draft, str):
            entry["detail"] = DRAFT_UNJUDGED
        elif draft != entry.get("observed_draft"):
            entry["detail"] = "input_changed"
        else:
            return False
        return True

    if moved():
        return
    if typed:
        entry["detail"] = None
        if hold_input(orca, entry):
            return
        if moved():
            return
        lines = orca.screen(entry["handle"])[0]
    elif cleared:
        entry["detail"] = None
        if not clear_input(orca, entry, lines):
            return
        if moved():
            return
        lines = orca.screen(entry["handle"])[0]
    record = host_record(entry)
    if queue:
        if record != "busy":
            entry["detail"] = "busy"
            return
        send_queued(orca, entry, marker)
        return
    if record in ("busy", "owing") or (record is None and not orca.idle(entry["handle"])):
        entry["detail"] = "turn_started"
        return
    entry["before"] = result_counts(lines)
    entry["before_lines"] = lines
    entry["transcript"] = (marker or {}).get("transcript_path")
    entry["transcript_offset"] = transcript_size(entry["transcript"])
    entry["marker_before"] = parse_time((marker or {}).get("written_at")) or 0.0
    entry["marker_snapshot"] = marker
    entry["sent_at"] = time.time()
    orca.send(entry["handle"], COMMANDS[entry["actions"][0]])
    entry["status"] = "sent"


def drive(orca: Orca, sessions: list[dict], state: dict, deadline: float, sleep: Callable[[float], None] = time.sleep, expire: str = "skipped") -> None:
    """Send commands until `deadline`, then stop starting new ones and keep verifying the ones already sent.

    A session still pending at the deadline takes the `expire` status: `skipped`, or `deferred` for the helper.
    A draft that still cannot be restored after the foreground wait is deferred with its restoration state.
    """
    run_id = state.get("run_id")
    while True:
        if time.time() >= deadline:
            for entry in sessions:
                if entry["status"] == "pending":
                    expire_entry(entry, expire)
        active = [entry for entry in sessions if entry["status"] in OPEN_STATUSES
                  or (entry.get("input_held") and not entry.get("held_input_run"))]
        if not active:
            return
        try:
            live = {item.get("handle"): item for item in orca.terminals()}
        except RefreshError:
            live = None
        for entry in active:
            if release_held(orca, entry, live):
                if run_id and entry["status"] == "restoring" and time.time() >= entry["restore_started"] + RESTORE_WAIT_SECONDS:
                    defer_held(entry, run_id)
                continue
            if live is None:
                entry["detail"] = "terminal_list_unavailable"
                continue
            if entry["status"] == "pending" and time.time() >= deadline:
                expire_entry(entry, expire)
                continue
            try:
                step(orca, entry, state["hosts"][entry["host"]], live)
            except RefreshError as error:
                if error.code in claims.TRANSIENT:
                    entry["detail"] = error.code
                else:
                    entry.update(status="failed", detail=error.code)
        claims.sweep(sessions)
        sleep(POLL_SECONDS)
