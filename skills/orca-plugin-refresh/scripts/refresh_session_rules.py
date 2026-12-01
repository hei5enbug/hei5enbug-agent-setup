"""Pure decisions about a refresh entry that read no terminal and touch no session state."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from refresh_core import SESSION_CONTEXT
from refresh_screen import composer_bounds


def agent_host(terminal: dict) -> str | None:
    identity = str(terminal.get("agentIdentity") or "").strip().lower()
    if identity in {"claude", "claude-code", "claude code"}:
        return "claude"
    return "codex" if identity == "codex" else None


def compact_reason(host: str, marker: dict | None, target: dict, mode: str) -> str | None:
    if mode == "never":
        return None
    if mode == "always":
        return "requested"
    if marker is None:
        return "session_started_before_markers"
    if marker.get("schema") != SESSION_CONTEXT.MARKER_SCHEMA or marker.get("host") != host:
        return "marker_unrecognized"
    if marker.get("digest") != target.get("digest"):
        return "instructions_changed"
    loaded_root = marker.get("root")
    if host == "codex" and loaded_root != target.get("root"):
        return "codex_root_replaced"
    if host == "claude" and not (isinstance(loaded_root, str) and Path(loaded_root).is_dir()):
        return "claude_root_removed"
    return None


def leftover_of(text: str, line: object) -> bool:
    """True when the line holds a non-empty piece of `text` at its start or end, which is what an interrupted clear leaves."""
    return isinstance(line, str) and bool(line.strip()) and (text.startswith(line) or text.endswith(line))


def typed_length(entry: dict, lines: Sequence[str]) -> int:
    """How many characters the input line may hold, from the observed draft and the composer on screen."""
    draft = entry.get("observed_draft")
    length = len(draft) if isinstance(draft, str) else 0
    if entry["host"] == "codex":
        prompts = [line.strip()[1:].strip() for line in lines if line.strip().startswith("›")]
        return max(length, len(prompts[-1]) if prompts else 0)
    bounds = composer_bounds(lines)
    if bounds is not None:
        length = max(length, sum(len(line.strip()) for line in lines[bounds[0] + 1:bounds[1]]))
    return length
