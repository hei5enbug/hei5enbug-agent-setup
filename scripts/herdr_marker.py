"""Records of the interactive sessions in Herdr terminals: which instructions each loaded and where its transcript is.

Two cores on one machine can both have a terminal `t1`, and a core reuses no creation time, so the core's socket, the
address, and the creation time together name one terminal.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

import approval_state_store
import herdr_core

FOLDER = "herdr-terminals"
ADDRESS = re.compile(r"[A-Za-z0-9]{1,32}")


def folder() -> Path:
    return approval_state_store.state_dir().parent / FOLDER


def identity(shown: Mapping | None, env: Mapping[str, str] | None = None) -> dict | None:
    """The values that name one terminal of one core, from its `hc get` record."""
    if shown is None or type(shown.get("created_ms")) is not int or not ADDRESS.fullmatch(str(shown.get("address"))):
        return None
    return {"app": "herdr", "terminal": shown["address"], "created_ms": shown["created_ms"],
            "socket": str(herdr_core.socket_path(env).resolve())}


def path_of(key: Mapping) -> Path:
    core = hashlib.sha256(str(key["socket"]).encode()).hexdigest()[:16]
    return folder() / f"{core}-{key['terminal']}-{key['created_ms']}.json"


def own_identity() -> dict | None:
    terminal = os.environ.get("HC_TERMINAL_ID")
    return identity(herdr_core.terminal(terminal, timeout=herdr_core.PATIENT_SECONDS)) if terminal else None


def read(key: Mapping | None) -> dict | None:
    """The marker of a terminal, or None when it has none or names another terminal."""
    if key is None:
        return None
    try:
        value = json.loads(path_of(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and all(value.get(name) == key[name] for name in key) else None
