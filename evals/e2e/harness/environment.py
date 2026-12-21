"""Per-run environment snapshot: tool versions, installed plugins, config hashes, and what was removed."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

from .config import INSTALLED_PLUGINS_RECORD, REMOVED_ENV_NAMES, REMOVED_ENV_PREFIX
from .matrix import read_json

Runner = Callable[[list[str], Path | None], str | None]
CLAUDE_HOME_NAME = "claude-home"


def claude_config_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    return Path(source.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def codex_home(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    return Path(source.get("CODEX_HOME") or Path.home() / ".codex")


def recorded_homes(result_dir: Path) -> dict[str, str]:
    return (read_json(result_dir / "command.json", {}) or {}).get("env") or {}


def run_claude_home(result_dir: Path) -> Path:
    if "CLAUDE_CONFIG_DIR" in recorded_homes(result_dir):
        return result_dir / CLAUDE_HOME_NAME
    return claude_config_dir()


FIXTURE_PASSED_ENV = "HARNESS_FIXTURE_PASSED_{host}"


def write_launchers(
    result_dir: Path, homes: Mapping[str, str], binaries: Mapping[str, str | None], plugin_paths: tuple[str, ...],
    real_binaries: Mapping[str, str | None] | None = None,
) -> Path:
    """Write one launcher per host. When a task puts its own fake host program first, the launcher starts that fake
    and marks the call; a fake that passes the call on by searching PATH reaches the launcher again, which then clears
    the mark and starts the real host, so the two never call each other forever."""
    launchers = result_dir.absolute() / "bin"
    launchers.mkdir(exist_ok=True)
    setup = "\n".join(f"export {key}={shlex.quote(value)}" for key, value in homes.items())
    path = shlex.quote(str(launchers))
    for host, binary in binaries.items():
        if binary is None:
            continue
        launcher = launchers / host
        setup_host = ""
        if host == "claude":
            setup_host = (
                'export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1\n'
                f'export CLAUDE_CODE_PLUGIN_DIRS={shlex.quote(os.pathsep.join(plugin_paths))}\n'
            )
        real = (real_binaries or {}).get(host) or binary
        start = launch_line(result_dir, host, binary)
        if os.path.abspath(real) != os.path.abspath(binary):
            mark = FIXTURE_PASSED_ENV.format(host=host.upper())
            start = (f'if [ -n "${{{mark}-}}" ]; then unset {mark}; {launch_line(result_dir, host, real)}; fi\n'
                     f'export {mark}=1\n{start}')
        launcher.write_text(
            f'#!/bin/sh\n{setup}\n'
            f'case "${{PATH-}}" in {path}|{path}:*) ;; *) export PATH={path}:"${{PATH:-/usr/bin:/bin}}" ;; esac\n'
            f'{setup_host}{start}\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
    return launchers


def launch_line(result_dir: Path, host: str, binary: str) -> str:
    """The exec line that starts `binary` for `host`; Claude goes through its settings launcher."""
    if host != "claude":
        return f'exec {shlex.quote(os.path.abspath(binary))} "$@"'
    settings = result_dir.absolute() / "nested-settings.json"
    if not settings.is_file():
        settings = settings.with_name("settings.json")
    launch = shlex.join([
        sys.executable, str(Path(__file__).with_name("claude_launch.py")), "launch", str(settings), os.path.abspath(binary),
    ])
    return f'exec {launch} "$@"'


def run_command(command: list[str], cwd: Path | None = None) -> str | None:
    """Run a short read-only command and return stdout, or None when it cannot run or fails."""
    try:
        completed = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def is_removed_env_name(name: str) -> bool:
    return name.startswith(REMOVED_ENV_PREFIX) or name in REMOVED_ENV_NAMES


def child_environment(base: Mapping[str, str], extra: Mapping[str, str]) -> tuple[dict[str, str], list[str]]:
    """Return the child env without ORCA_* variables and the variables that load plugins, plus the sorted removed names."""
    removed = sorted(name for name in base if is_removed_env_name(name))
    kept = {name: value for name, value in base.items() if not is_removed_env_name(name)}
    return {**kept, **extra}, removed


def _profile_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {path.name} of the Claude Code profile: {error}") from error
    return data if isinstance(data, dict) else {}


def profile_plugin_ids(config_dir: Path) -> list[str]:
    """Every plugin id the profile installs or enables, read from its installed-plugins record and its settings file."""
    installed = _profile_json(config_dir / INSTALLED_PLUGINS_RECORD).get("plugins")
    enabled = _profile_json(config_dir / "settings.json").get("enabledPlugins")
    ids = [*(installed if isinstance(installed, dict) else {}), *(enabled if isinstance(enabled, dict) else {})]
    return sorted(set(ids))


def profile_plugin_paths(config_dir: Path) -> set[Path]:
    plugins = _profile_json(config_dir / INSTALLED_PLUGINS_RECORD).get("plugins")
    if not isinstance(plugins, dict):
        return set()
    return {Path(path) for installs in plugins.values() if isinstance(installs, list)
            for install in installs if isinstance(install, dict)
            if isinstance(path := install.get("installPath"), str) and Path(path).is_absolute()}


def _parsed(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def capture_base(claude_bin: str, repo_root: Path, run: Runner = run_command, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Facts that do not change between runs of one campaign; capture them once."""
    source = os.environ if env is None else env
    dirty = run(["git", "status", "--porcelain"], repo_root)
    return {
        "claude_version": run([claude_bin, "--version"], None),
        "codex_version": run(["codex", "--version"], None),
        "claude_plugin_list": _parsed(run([claude_bin, "plugin", "list", "--json"], None)),
        "claude_settings_sha256": file_sha256(claude_config_dir(source) / "settings.json"),
        "codex_config_sha256": file_sha256(codex_home(source) / "config.toml"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "harness_git_head": run(["git", "rev-parse", "HEAD"], repo_root),
        "harness_git_dirty": bool(dirty),
    }


def run_snapshot(
    base: Mapping[str, Any], plugin: Mapping[str, Any], removed_env: list[str], instruction_isolation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """`instruction_isolation` names how a Claude Code run keeps the user's instruction files and auto memory out, and the limits that remain."""
    isolation = {"instruction_isolation": dict(instruction_isolation)} if instruction_isolation else {}
    return {**base, "removed_env_names": removed_env, "plugin_ref": plugin.get("ref"), "plugin_sha": plugin.get("sha"),
            "cap_transform": plugin.get("cap_transform"), "review_stand_in": plugin.get("review_stand_in"),
            "grader_review_model": (plugin.get("review_stand_in") or {}).get("model"), **isolation}
