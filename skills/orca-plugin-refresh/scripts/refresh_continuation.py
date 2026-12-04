from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import refresh_core as core
import refresh_install as installs


def caller_host() -> str | None:
    claude = bool(os.environ.get("CLAUDECODE"))
    codex = any(os.environ.get(name) for name in installs.CODEX_TURN_ENV)
    if claude != codex:
        return "claude" if claude else "codex"
    handle = os.environ.get(core.SESSION_CONTEXT.ORCA_TERMINAL_ENV)
    host = (core.read_marker(handle) or {}).get("host") if handle else None
    return host if host in core.HOSTS else None


def running_version(host: str | None, root: Path) -> str | None:
    if host is None:
        return None
    try:
        data = json.loads((root / f".{host}-plugin/plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("name") == core.PLUGIN and isinstance(data.get("version"), str):
        return data["version"]
    return None


def candidate(host: str | None, running: str | None, relative: Path, update: dict) -> Path | None:
    try:
        if host is None:
            raise core.RefreshError("caller_host_unknown", "Could not identify the host that started refresh.")
        entry = update["hosts"].get(host, {})
        error = entry.get("error")
        deferred = error and error["code"] in {
            "codex_turn_in_progress", "update_deferred_active_session", "update_deferred_unknown_session_state",
        }
        if deferred or entry.get("local_source"):
            install = installs.installed(host)
            installs.validate_install(host, install)
        elif error:
            raise core.RefreshError(error["code"], error["message"])
        else:
            install = {"root": entry.get("root"), "version": entry.get("after_version")}
            if not install["root"] or not Path(install["root"]).is_dir():
                raise core.RefreshError(f"{host}_root_missing", f"The installed {host} plugin directory is unavailable.")
        version = install["version"]
        if not all(isinstance(value, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value) for value in (running, version)):
            raise core.RefreshError("script_version_unknown", "Could not compare the running and installed plugin versions.")
        if tuple(map(int, running.split("."))) >= tuple(map(int, version.split("."))):
            return None
        root = Path(install["root"])
        script = root / relative
        if not installs.inside(root, script):
            raise core.RefreshError("installed_script_outside_root", "The installed script points outside the validated plugin directory.")
        update["script_switch"] = {"running_version": running, "installed_version": version}
        return script
    except core.RefreshError as error:
        update["script_warning"] = {"code": error.code, "reason": error.message}
    except (OSError, ValueError, RuntimeError):
        update["script_warning"] = {"code": "plugin_check_failed", "reason": "Could not check the installed plugin files."}
    return None


# Load the installed copy once, including releases whose script predates the handoff.
BOOTSTRAP = '''
import json
import runpy
import sys

path, run_id, mode, seconds, apply, pending = sys.argv[1:]
try:
    script = runpy.run_path(path)
    steps = [(name, script[function], args) for name, function, args in (
        ("apply", "command_apply", (run_id, mode, [], int(seconds))),
        ("orphans", "run_orphans", (run_id,)),
    )] if apply else []
    helper = script["hand_codex_job"] if pending else None
    spawn = script["spawn_self_apply"] if pending else None
    refresh_error = script["RefreshError"]
    handlers = [step for _, step, _ in steps] + ([helper, spawn] if pending else [])
    if not all(callable(handler) for handler in handlers) or not issubclass(refresh_error, Exception):
        raise TypeError
except BaseException as error:
    print("START_FAILED " + type(error).__name__)
    sys.exit(2)

print("STARTED", flush=True)
if helper:
    helper(run_id, spawn)
results = {}
for name, step, args in steps:
    try:
        results[name] = step(*args)
    except refresh_error as error:
        results[name] = {"ok": False, "error": {"code": error.code, "message": error.message}}
print("RESULT " + json.dumps(results))
'''


def run_installed(script: Path, run_id: str, mode: str, seconds: int, apply: bool, pending: bool) -> tuple[dict, str | None, int | None]:
    """Return action results, a startup failure reason, or the exit status of a failed action process."""
    if not script.is_file():
        return {}, "file_missing", None
    try:
        result = subprocess.run([sys.executable, "-I", "-c", BOOTSTRAP, str(script), run_id, mode, str(seconds),
                                 "1" if apply else "", "1" if pending else ""],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                encoding="utf-8", errors="replace", check=False)
    except OSError as error:
        return {}, type(error).__name__, None

    lines = result.stdout.splitlines()
    if "STARTED" not in lines:
        reason = next((line.removeprefix("START_FAILED ") for line in reversed(lines) if line.startswith("START_FAILED ")),
                      f"exit_status_{result.returncode}")
        return {}, reason, None
    if result.returncode:
        return {}, None, 128 - result.returncode if result.returncode < 0 else result.returncode
    if lines[-1].startswith("RESULT "):
        try:
            output = json.loads(lines[-1].removeprefix("RESULT "))
        except json.JSONDecodeError:
            return {}, None, 2
        if isinstance(output, dict) and (not apply or all(isinstance(output.get(step), dict) for step in ("apply", "orphans"))):
            return output, None, None
    return {}, None, 2
