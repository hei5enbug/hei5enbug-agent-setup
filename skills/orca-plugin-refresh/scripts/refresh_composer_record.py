from __future__ import annotations

import json

import refresh_process
from refresh_core import RefreshError, claude_session_id, parse_time, plugin_state_path, read_marker


def read_composer_record(handle: str, marker: dict | None = None, system: refresh_process.ProcessOs | None = None) -> dict | None:
    marker = read_marker(handle) if marker is None else marker
    session_id = claude_session_id(marker) if (marker or {}).get("host") == "claude" else None
    if session_id is None:
        return None
    path = plugin_state_path() / "composer" / f"{session_id}.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("session_id") != session_id:
            return None
        written = parse_time(record.get("written_at"))
        length = record.get("typed_length")
        if written is None or type(length) is not int or length < 0:
            return None
        os_calls = system or refresh_process.ProcessOs()
        process = refresh_process.find_session_process(handle, os_calls)
        started = os_calls.started_at(process.pid) if process is not None else None
    except (OSError, ValueError, OverflowError, RefreshError):
        return None
    return record if started is not None and written > started else None
