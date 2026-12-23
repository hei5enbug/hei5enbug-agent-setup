"""Typed input the refresh holds in memory, or in a run-state file, while it clears the line for a command."""

from __future__ import annotations

from pathlib import Path

from refresh_core import HANDLE, run_path, save_json

HELD_INPUT: dict[str, str] = {}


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
