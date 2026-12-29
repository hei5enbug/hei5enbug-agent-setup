"""The Herdr window, read through `herdr-app`, which starts nothing when no window is open."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator

WINDOW_SECONDS = 2.0


def window_call(*arguments: str) -> object | None:
    """The JSON that a `herdr-app` command prints, or None when no window is open or the call fails."""
    program = shutil.which("herdr-app")
    if program is None:
        return None
    try:
        result = subprocess.run([program, *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=WINDOW_SECONDS, check=False)
        value = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None if isinstance(value, dict) and value.get("error") else value


def objects(value: object) -> Iterator[dict]:
    if isinstance(value, dict):
        yield value
    for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from objects(item)


def holds(value: object, terminal: str) -> bool:
    return any(terminal in (item.get("address"), item.get("terminal"), item.get("id")) for item in objects(value))


def spaces() -> list[dict] | None:
    """The spaces of the open window, or None when none is open."""
    listing = window_call("ls")
    return None if listing is None else [item for item in objects(listing) if isinstance(item.get("tabs"), list)]


def tab_of(terminal: str) -> str | None:
    """The ID of the tab that shows a terminal, or None when no window is open or no tab shows it."""
    for space in spaces() or ():
        for tab in space["tabs"]:
            if isinstance(tab, dict) and isinstance(tab.get("id"), str) and holds(
                    {key: value for key, value in tab.items() if key != "id"}, terminal):
                return tab["id"]
    return None


def close_if_empty(space: str) -> bool:
    """Close a space that holds no terminal. A space whose tabs cannot be read stays."""
    row = next((item for item in spaces() or () if item.get("id") == space), None)
    if row is None or any(item.get("terminal") or item.get("address") or item.get("panes") for item in objects(row["tabs"])):
        return False
    return window_call("do", "space.close", "--id", space, "--confirmed", "true") is not None
