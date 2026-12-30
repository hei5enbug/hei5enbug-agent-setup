from __future__ import annotations

import fcntl
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Sequence


PLUGIN = "hei5enbug-agent-setup"
MARKETPLACE = "hei5enbug"
PLUGIN_ID = f"{PLUGIN}@{MARKETPLACE}"
PLUGIN_ROOT = Path(__file__).resolve().parents[3]
HOSTS = ("claude", "codex")
RUN_ID = re.compile(r"^[0-9a-f]{32}$")
HANDLE = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
CLAUDE_SESSION_ID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z-]{7,79}$")
RUN_STATE_WAIT_SECONDS = 60.0
SESSIONS_LOCK_WAIT_SECONDS = 30.0
HOST_COMMAND_TIMEOUT = 180.0
FOLLOW_UP_SECONDS = 6 * 60 * 60
SUBCOMMAND_WORDS = 3
HERDR = "herdr:"


class RefreshError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def error_result(error: RefreshError) -> dict:
    return {"ok": False, "error": {"code": error.code, "message": error.message}}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def parse_time(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def load_plugin_script(name: str):
    path = PLUGIN_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"hei5enbug_{name}", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise RefreshError("plugin_incomplete", f"The plugin's {name}.py is missing.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SESSION_CONTEXT = load_plugin_script("session_context")
CODEX_HOOK_TRUST = load_plugin_script("codex_hook_trust")


def load_shared(name: str):
    """A module of the plugin's `scripts` folder, imported under its own name."""
    folder = str(PLUGIN_ROOT / "scripts")
    if folder not in sys.path:
        sys.path.append(folder)
    return importlib.import_module(name)


def is_herdr(handle: object) -> bool:
    return isinstance(handle, str) and handle.startswith(HERDR)


def herdr_address(handle: str) -> str:
    """The terminal address in a Herdr handle, `herdr:<core>:<address>:<creation time>`."""
    return handle.split(":")[2]


def shown_terminal(handle: str) -> str:
    """The terminal as reports name it: the suffix of an Orca handle, the address of a Herdr one."""
    return herdr_address(handle) if is_herdr(handle) else f"…{handle[-6:]}"


def herdr_marker_folder() -> Path:
    return plugin_state_path() / "herdr-terminals"


def handle_in(env: dict[str, str]) -> str | None:
    """The handle of the terminal that a process environment names: the Orca one, else the newest Herdr marker's."""
    handle = env.get("ORCA_TERMINAL_HANDLE")
    if handle or not env.get("HC_TERMINAL_ID"):
        return handle
    found = sorted(herdr_marker_folder().glob(f"{herdr_core_key(env)}-{env['HC_TERMINAL_ID']}-*.json"), key=lambda path: path.stat().st_mtime)
    return HERDR + found[-1].stem.replace("-", ":") if found else None


def herdr_core_key(env: dict[str, str]) -> str:
    return hashlib.sha256(str(Path(env.get("HC_TERMINAL_SOCKET", "")).resolve()).encode()).hexdigest()[:16]


def runs_in(env: dict[str, str], handle: str) -> bool:
    """Whether a process environment names the terminal of the handle."""
    if not is_herdr(handle):
        return env.get("ORCA_TERMINAL_HANDLE") == handle
    return env.get("HC_TERMINAL_ID") == herdr_address(handle) and herdr_core_key(env) == handle.split(":")[1]


def marker_file(handle: str) -> Path | None:
    if not HANDLE.fullmatch(handle):
        return None
    if is_herdr(handle):
        return herdr_marker_folder() / f"{handle.removeprefix(HERDR).replace(':', '-')}.json"
    directory = SESSION_CONTEXT.marker_directory()
    return directory / f"{handle}.json" if directory is not None else None


def read_marker(handle: str) -> dict | None:
    path = marker_file(handle)
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def claude_session_id(marker: dict | None) -> str | None:
    path = (marker or {}).get("transcript_path")
    stem = Path(path).stem if isinstance(path, str) and path.endswith(".jsonl") else None
    return stem if stem and CLAUDE_SESSION_ID.fullmatch(stem) else None


def executable(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RefreshError("command_missing", f"Required command is unavailable: {name}.")
    return os.path.abspath(path)


def command_name(argv: Sequence[str]) -> str:
    """The executable name followed by its leading non-option words, such as `codex plugin list`."""
    words = [Path(argv[0]).name]
    for word in argv[1:]:
        if word.startswith("-") or len(words) > SUBCOMMAND_WORDS:
            break
        words.append(word)
    return " ".join(words)


def run(argv: Sequence[str], *, timeout: float = 60.0, check: bool = True, cwd: Path | None = None,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False, cwd=cwd, **({"env": env} if env is not None else {}))
    except subprocess.TimeoutExpired as error:
        raise RefreshError("command_timeout", f"{command_name(argv)} did not finish in {int(timeout)} seconds.") from error
    except OSError as error:
        raise RefreshError("command_failed", f"{Path(argv[0]).name} could not start.") from error
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
        raise RefreshError("command_failed", f"{Path(argv[0]).name} {' '.join(argv[1:3])} failed: {detail[0][:200]}")
    return result


def run_json(argv: Sequence[str], *, timeout: float = 60.0) -> object:
    result = run(argv, timeout=timeout)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RefreshError("invalid_json", f"{Path(argv[0]).name} returned unreadable JSON.") from error


def plugin_list(host: str, marketplace: str) -> object:
    """The host's plugin list. Codex reads one marketplace only: without that filter it also waits for OpenAI's remote
    catalog, and a catalog that does not answer would stop a run between the install and the resume of its sessions."""
    scope = ["--marketplace", marketplace] if host == "codex" else []
    return run_json([executable(host), "plugin", "list", "--json", *scope], timeout=HOST_COMMAND_TIMEOUT)


def plugin_state_path() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / PLUGIN


def state_root() -> Path:
    root = plugin_state_path() / "orca-plugin-refresh"
    (root / "runs").mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def run_path(run_id: str) -> Path:
    if not RUN_ID.fullmatch(run_id):
        raise RefreshError("invalid_run_id", "The run ID is invalid.")
    return state_root() / "runs" / f"{run_id}.json"


def save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=1)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_run(run_id: str) -> dict:
    try:
        return json.loads(run_path(run_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RefreshError("run_missing", "No saved update run matches that ID.") from error


@contextmanager
def exclusive(name: str, wait_seconds: float = 0.0) -> Iterator[None]:
    """Hold one machine-wide lock, waiting up to `wait_seconds` for another process to release it."""
    path = state_root() / f"{name}.lock"
    deadline = time.time() + wait_seconds
    with path.open("a+") as handle:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as error:
                if time.time() >= deadline:
                    raise RefreshError("already_running", "Another refresh run is still typing into a session.") from error
                time.sleep(1.0)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def update_run(run_id: str, change: Callable[[dict], dict | None]) -> dict:
    """Read, change, and save one run's state under its own short lock, so concurrent writers never lose an update.

    A `change` that returns None saves nothing.
    """
    with exclusive("run-state", wait_seconds=RUN_STATE_WAIT_SECONDS):
        saved = change(load_run(run_id))
        if saved is None:
            return load_run(run_id)
        save_json(run_path(run_id), saved)
        return saved
