"""The Herdr core this session can reach: its socket, its terminals, its message tags, and its settings."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import socket
import subprocess
from collections.abc import Mapping
from pathlib import Path

MESSAGE_START = re.compile(r"<hc(?=[\s>])")
MESSAGE_END = "</hc>"
CONNECT_SECONDS = 0.5
READ_SECONDS = 1.5
# For a hook that records or cleans up, or a detached helper: a slow answer must not look like a lost terminal.
PATIENT_SECONDS = 5.0


def in_terminal(env: Mapping[str, str] | None = None) -> bool:
    return bool((os.environ if env is None else env).get("HC_TERMINAL_ID"))


def parsed_settings(text: str) -> dict:
    """The configuration values; without a TOML parser, on Python before 3.11, only the two keys this module reads."""
    try:
        import tomllib
    except ImportError:
        top = re.split(r"(?m)^\s*\[", text, maxsplit=1)[0]
        notes = re.search(r"(?m)^\s*notes\s*=\s*(true|false)\s*(?:#.*)?$", top)
        path = re.search(r"(?m)^\s*socket\s*=\s*[\"']([^\"']+)[\"']", top)
        return {**({"notes": notes[1] == "true"} if notes else {}), **({"socket": path[1]} if path else {})}
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


def settings(env: Mapping[str, str] | None = None) -> dict:
    """The herdr-core configuration; empty when it is missing or invalid, for which Herdr uses its defaults."""
    env = os.environ if env is None else env
    base = env.get("XDG_CONFIG_HOME") or os.path.join(env.get("HOME") or str(Path.home()), ".config")
    try:
        return parsed_settings(Path(base, "herdr-core", "config.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return {}


def typed_words_are_the_users(env: Mapping[str, str] | None = None) -> bool:
    """False in a Herdr terminal whose configuration turns the message tags off: typed text can be another agent's."""
    return not (in_terminal(env) and settings(env).get("notes") is False)


def without_messages(text: str) -> str:
    """The text without what Herdr typed. Herdr does not escape a closing tag inside a message, so everything from the
    first opening tag to the last closing tag is dropped, and everything after an opening tag that is never closed."""
    start = MESSAGE_START.search(text)
    if start is None:
        return text
    end = text.rfind(MESSAGE_END)
    rest = text[end + len(MESSAGE_END):] if end >= start.end() else ""
    return (text[:start.start()] + "\n" + rest).strip()


def template_command(name: str, env: Mapping[str, str] | None = None) -> list[str] | None:
    """The command of the template with this name, empty when it cannot be read; None when no such template exists.
    Herdr looks for a template before a program."""
    env = os.environ if env is None else env
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        return None
    base = env.get("XDG_CONFIG_HOME") or os.path.join(env.get("HOME") or str(Path.home()), ".config")
    path = Path(base, "herdr-core", "templates", f"{name}.md")
    if not path.is_file():
        return None
    try:
        header = path.read_text(encoding="utf-8").split("---", 2)[1]
        value = re.search(r"(?m)^command:[ \t]*(\S.*?)[ \t]*$", header)
        words = json.loads(value[1]) if value and value[1].startswith("[") else shlex.split(value[1]) if value else []
        words = shlex.split(words[0]) if len(words) == 1 else words
    except (OSError, ValueError, IndexError):
        return []
    return words if isinstance(words, list) and all(isinstance(word, str) for word in words) else []


def socket_path(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    for name in ("HC_TERMINAL_SOCKET", "HC_SOCKET"):
        if env.get(name):
            return Path(env[name])
    configured = settings(env).get("socket")
    if isinstance(configured, str) and configured:
        return Path(configured).expanduser()
    session = env.get("HC_SESSION") or "default"
    if env.get("XDG_RUNTIME_DIR"):
        return Path(env["XDG_RUNTIME_DIR"], "herdr-core", f"{session}.sock")
    state = env.get("XDG_STATE_HOME") or os.path.join(env.get("HOME") or str(Path.home()), ".local", "state")
    return Path(state, "herdr-core", session, f"{session}.sock")


def running(env: Mapping[str, str] | None = None) -> bool:
    """Whether a core answers on its socket. An `hc` command would start a stopped core, so none is used here."""
    if not hasattr(socket, "AF_UNIX"):
        return False
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(CONNECT_SECONDS)
        try:
            probe.connect(str(socket_path(env)))
        except OSError:
            return False
    return True


def read_json(*arguments: str, env: Mapping[str, str] | None = None, timeout: float = READ_SECONDS) -> dict | None:
    """The JSON object an `hc` read prints, or None when no core runs or the read fails. It never starts a core."""
    program = shutil.which("hc", path=(os.environ if env is None else env).get("PATH"))
    if program is None or not running(env):
        return None
    try:
        result = subprocess.run([program, *arguments, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=timeout, check=False, env=None if env is None else dict(env))
        value = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def terminal(address: str, env: Mapping[str, str] | None = None, timeout: float | None = None) -> dict | None:
    return read_json("get", address, env=env, timeout=READ_SECONDS if timeout is None else timeout)


def status_of(record: Mapping) -> str | None:
    """The status word of a terminal, from `hc get` (an object) or `hc ls` (a word)."""
    status = record.get("status")
    if isinstance(status, Mapping):
        status = status.get("state")
    return status if isinstance(status, str) and status else None
