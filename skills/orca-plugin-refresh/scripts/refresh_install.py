from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Container, Sequence

import refresh_core as core
import refresh_process as processes
from refresh_codex_update import run_codex_update
from refresh_core import MARKETPLACE, PLUGIN, PLUGIN_ID, SESSION_CONTEXT, RefreshError, run_json


REQUIRED_HOOKS = {
    "claude": (
        ("SessionStart", "scripts/session_context.py"),
        ("SubagentStart", "scripts/session_context.py"),
        ("UserPromptSubmit", "scripts/session_context.py"),
        ("PreToolUse", "scripts/datagrip_guard.py"),
        ("PostToolUse", "scripts/language_guard.py"),
        ("Stop", "scripts/language_guard.py"),
    ),
    "codex": (
        ("SessionStart", "scripts/session_context.py"),
        ("SubagentStart", "scripts/session_context.py"),
        ("PreToolUse", "scripts/agent_guard.py"),
        ("PreToolUse", "scripts/datagrip_guard.py"),
        ("PermissionRequest", "scripts/datagrip_guard.py"),
        ("PostToolUse", "scripts/language_guard.py"),
        ("Stop", "scripts/language_guard.py"),
    ),
}
REQUIRED_HOOK_TARGETS = {host: tuple(dict.fromkeys(script for _, script in hooks)) for host, hooks in REQUIRED_HOOKS.items()}
DEFAULT_HOOKS = "./hooks/hooks.json"
HOOK_LAUNCHER = "scripts/hook_python.sh"
LAUNCHED_SCRIPT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.py")
HOOK_ROOT = "${CLAUDE_PLUGIN_ROOT}/"
CODEX_TURN_ENV = ("CODEX_THREAD_ID", "CODEX_SESSION_ID")
ROLLOUT_RECENT_SECONDS = 30 * 60
CODEX_INSTALL_LOCK_WAIT_SECONDS = 2 * core.HOST_COMMAND_TIMEOUT + 60.0
ROLLOUT_TAIL_BYTES = 64 * 1024
HOOKS_TRUST_WARNING = {"code": "codex_hooks_need_trust", "message": "The plugin's hooks or files changed, which resets Codex hook trust; review and trust the plugin hooks in Codex /hooks, or they are skipped."}
BUNDLE_SKIPPED_DIRS = frozenset({"__pycache__", ".venv"})
RUNTIME_PATHS = (
    "skills", "instructions", "scripts", "hooks", "config", "agents", "standalone-agents", ".claude-plugin", ".codex-plugin",
)
HOME_RECORD_WARNING = {"code": "claude_home_project_record", "message": "Claude Code recorded the user install again as a project install for the home folder because a session ran there; it points to the same install."}


def is_home_folder(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return Path(value).resolve() == Path.home().resolve()
    except (OSError, RuntimeError):
        return False


def home_record_pair(records: list[dict]) -> tuple[dict, dict] | None:
    """The enabled user record and the enabled home-folder project record that make up exactly two records, else None."""
    users = [record for record in records if record.get("scope") == "user"]
    projects = [record for record in records if record.get("scope") == "project"]
    if len(records) != 2 or len(users) != 1 or len(projects) != 1:
        return None
    user, project = users[0], projects[0]
    if user.get("enabled") is not True or project.get("enabled") is not True or not is_home_folder(project.get("projectPath")):
        return None
    return user, project


def resolves_together(first: object, second: object, *, parents: bool = False) -> bool:
    """Whether two install paths resolve to one location, or with `parents`, to one plugin folder that holds the versions."""
    if not isinstance(first, str) or not first or not isinstance(second, str) or not second:
        return False
    if first == second and not parents:
        return True
    try:
        if parents:
            first, second = os.path.dirname(first), os.path.dirname(second)
        return os.path.realpath(first, strict=True) == os.path.realpath(second, strict=True)
    except (OSError, ValueError):
        return False


def effective_claude_record(records: list[dict], *, allow_drift: bool = False) -> tuple[dict | None, bool]:
    """The one record that stands for a plugin in Claude Code's list, and whether a home-folder project record was merged into it.

    Two records merge only when they are an enabled user record and an enabled project record for the home folder with the same
    version and matching install paths. Distinct paths match only when both resolve to the same location. With `allow_drift`, a
    pair whose versions differ also merges when both install paths sit in one plugin folder, so an update can repair it.
    """
    if len(records) == 1:
        return records[0], False
    pair = home_record_pair(records)
    if pair is None:
        return None, False
    user, project = pair
    version = user.get("version")
    if not isinstance(version, str) or not version:
        return None, False
    if version == project.get("version"):
        return (user, True) if resolves_together(user.get("installPath"), project.get("installPath")) else (None, False)
    drifted = allow_drift and isinstance(project.get("version"), str) and project.get("version")
    if drifted and resolves_together(user.get("installPath"), project.get("installPath"), parents=True):
        return user, True
    return None, False


def installed(host: str, *, allow_drift: bool = False) -> dict:
    if host == "claude":
        payload = core.plugin_list("claude", MARKETPLACE)
        records = [item for item in payload if isinstance(item, dict) and item.get("id") == PLUGIN_ID] if isinstance(payload, list) else []
        record, merged = effective_claude_record(records, allow_drift=allow_drift)
        if record is None or record.get("enabled") is not True:
            raise RefreshError("claude_plugin_missing", "The Claude Code plugin is not installed and enabled exactly once.")
        matches = [record]
        root = Path(str(record.get("installPath") or ""))
    else:
        merged = False
        payload = core.plugin_list("codex", MARKETPLACE)
        items = payload.get("installed") if isinstance(payload, dict) else None
        matches = [item for item in items if isinstance(item, dict) and item.get("pluginId") == PLUGIN_ID] if isinstance(items, list) else []
        if len(matches) != 1 or matches[0].get("enabled") is not True:
            raise RefreshError("codex_plugin_missing", "The Codex plugin is not installed and enabled exactly once.")
        root = codex_home() / "plugins" / "cache" / MARKETPLACE / PLUGIN / str(matches[0].get("version"))
    version = matches[0].get("version")
    if not isinstance(version, str) or not root.is_absolute() or not root.is_dir():
        raise RefreshError(f"{host}_root_missing", f"The installed {host} plugin directory is unavailable.")
    return {"version": version, "root": root.resolve().as_posix(), "item": matches[0], "home_project_record": merged}


def claude_unreleased_changes() -> tuple[list[str], str | None]:
    """Runtime files the Claude marketplace has but a same-version install cannot pick up, or why that is unknown."""
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        record = json.loads((config / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
        installed_sha = record["plugins"][PLUGIN_ID][0]["gitCommitSha"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return [], "installed commit is not recorded"
    try:
        marketplaces = run_json([core.executable("claude"), "plugin", "marketplace", "list", "--json"])
    except RefreshError as error:
        return [], error.message
    entries = [item for item in marketplaces if isinstance(item, dict) and item.get("name") == MARKETPLACE] if isinstance(marketplaces, list) else []
    if len(entries) != 1 or not isinstance(entries[0].get("installLocation"), str):
        return [], "the marketplace clone is not listed"
    clone = entries[0]["installLocation"]
    head = core.run([core.executable("git"), "-C", clone, "rev-parse", "HEAD"], check=False)
    if head.returncode != 0 or not head.stdout.strip():
        return [], "the marketplace revision is unreadable"
    if head.stdout.strip() == installed_sha:
        return [], None
    diff = core.run([core.executable("git"), "-C", clone, "diff", "--name-only", installed_sha, head.stdout.strip(), "--", *RUNTIME_PATHS], check=False)
    if diff.returncode != 0:
        return [], "the installed commit is not in the marketplace clone"
    return [line for line in diff.stdout.splitlines() if line.strip()], None


def inside(root: Path, path: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def validate_claude_mod(root: Path, manifest: dict) -> None:
    missing = RefreshError("plugin_hook_target_missing", "An installed claude plugin mod file is missing.")
    hooks = manifest.get("hooks")
    if isinstance(hooks, list):
        hooks = hooks[0] if hooks else None
    if not isinstance(hooks, str) or not hooks:
        raise missing
    config_path = root / hooks
    if not inside(root, config_path) or not config_path.is_file():
        raise missing
    try:
        modules = json.loads(config_path.read_text(encoding="utf-8")).get("modules")
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError) as error:
        raise missing from error
    if not isinstance(modules, list) or not modules:
        raise missing
    for module in modules:
        module_path = config_path.parent / module if isinstance(module, str) and module else None
        if module_path is None or not inside(root, module_path) or not module_path.is_file():
            raise missing


def read_manifest(host: str, root: Path, plugin: str, version: str) -> dict:
    manifest_path = root / (".claude-plugin/plugin.json" if host == "claude" else ".codex-plugin/plugin.json")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RefreshError("plugin_manifest_missing", f"The installed {host} plugin manifest is unavailable or unreadable.") from error
    if not isinstance(manifest, dict) or manifest.get("name") != plugin or manifest.get("version") != version:
        raise RefreshError("plugin_manifest_mismatch", f"The installed {host} plugin manifest does not match version {version}.")
    return manifest


def hook_file_entries(host: str, manifest: dict | None) -> list[tuple[str, bool]]:
    """Return the hook file paths the host loads, in load order, each with whether another check owns it.

    Claude Code always loads hooks/hooks.json and then merges the manifest `hooks` paths; the first listed path is
    the mod config, which validate_claude_mod checks. Codex loads the manifest `hooks` paths, or hooks/hooks.json
    when the manifest lists none.
    """
    value = manifest.get("hooks") if isinstance(manifest, dict) else None
    listed = [value] if isinstance(value, str) else list(value) if isinstance(value, list) else []
    entries = [(DEFAULT_HOOKS, False)] if host == "claude" else []
    entries += [(item, host == "claude" and index == 0) for index, item in enumerate(listed)]
    if not entries:
        entries = [(DEFAULT_HOOKS, False)]
    seen: set = set()
    return [(path, owned) for path, owned in entries
            if not isinstance(path, str) or not (path in seen or seen.add(path))]


def read_hook_file(host: str, root: Path, entry: str, strict: bool, owned: bool) -> tuple[bytes, dict] | None:
    """Read one hook file; None means it is skipped, and a problem it cannot skip raises."""
    invalid = RefreshError("plugin_hooks_invalid", f"The installed {host} plugin hooks are unsupported.")
    missing = RefreshError("plugin_hooks_missing", f"The installed {host} plugin hooks are unavailable or unreadable.")
    path = root / entry if isinstance(entry, str) and entry.startswith("./") else None
    if path is None or not inside(root, path):
        if strict and not owned:
            raise invalid
        return None
    try:
        data = path.read_bytes()
        payload = json.loads(data.decode("utf-8"))
    except FileNotFoundError as error:
        if strict and not owned:
            raise missing from error
        return None
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        if owned:
            return None
        raise missing from error
    if not isinstance(payload, dict) or not isinstance(payload.get("hooks"), dict):
        if owned or (not strict and entry != DEFAULT_HOOKS):
            return None
        raise invalid
    return data, payload["hooks"]


def scan_hook_events(host: str, root: Path, events: dict, strict: bool) -> set[tuple[str, str]]:
    """Require every plugin-root hook target in one hook file to exist; return each (event, script) it registers."""
    invalid = RefreshError("plugin_hooks_invalid", f"The installed {host} plugin hooks are unsupported.")
    unsupported_target = RefreshError("plugin_hooks_invalid", f"The installed {host} plugin hook target is unsupported.")
    seen_targets: set[tuple[str, str]] = set()
    for event, groups in events.items():
        if not isinstance(groups, list):
            raise invalid
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                raise invalid
            for entry in entries:
                if not isinstance(entry, dict) or (entry.get("type") == "command" and not isinstance(entry.get("command"), str)):
                    raise invalid
                if entry.get("type") != "command":
                    if strict:
                        raise invalid
                    continue
                try:
                    argv = shlex.split(entry["command"])
                except ValueError as error:
                    if strict:
                        raise invalid from error
                    continue
                hits = [index for index, item in enumerate(argv) if item.startswith(HOOK_ROOT)]
                if strict and not any(hits):
                    raise unsupported_target
                for index in hits:
                    relative_target = argv[index].removeprefix(HOOK_ROOT)
                    targets = [relative_target]
                    if relative_target == HOOK_LAUNCHER:
                        script = argv[index + 1] if index + 1 < len(argv) else ""
                        if not LAUNCHED_SCRIPT.fullmatch(script):
                            raise unsupported_target
                        targets.append(f"scripts/{script}")
                    for target in targets:
                        if not (root / target).is_file():
                            raise RefreshError("plugin_hook_target_missing", f"An installed {host} plugin hook target is missing.")
                    seen_targets.add((event, targets[-1]))
    return seen_targets


def check_hooks(host: str, root: Path, strict: bool, manifest: dict | None = None) -> tuple[bytes | None, set[tuple[str, str]]]:
    """Read the hook files the host loads and require every plugin-root hook target to exist.

    Strict mode is this plugin's contract: every file the host loads must exist and every hook must be a recognizable
    command. Otherwise a missing file is allowed and hooks without a plugin-root target are skipped. The returned
    bytes cover every loaded file in load order, so a change to any of them changes the digest; None means no file.
    """
    records: list[bytes] = []
    seen_targets: set[tuple[str, str]] = set()
    for entry, owned in hook_file_entries(host, manifest):
        loaded = read_hook_file(host, root, entry, strict, owned)
        if loaded is None:
            continue
        data, events = loaded
        if strict and not events:
            raise RefreshError("plugin_hooks_invalid", f"The installed {host} plugin hooks are unsupported.")
        seen_targets |= scan_hook_events(host, root, events, strict)
        records.append(entry.encode("utf-8") + b"\0" + data + b"\0")
    return (b"".join(records) if records else None), seen_targets


def validate_install(host: str, install: dict) -> dict:
    root = Path(install["root"])
    manifest = read_manifest(host, root, PLUGIN, install["version"])
    hooks_bytes, seen_targets = check_hooks(host, root, strict=True, manifest=manifest)
    if not set(REQUIRED_HOOKS[host]) <= seen_targets:
        raise RefreshError("plugin_hook_target_missing", f"The installed {host} plugin hooks omit a required target.")
    if hooks_bytes is None:
        raise RefreshError("plugin_hooks_missing", f"The installed {host} plugin hooks are unavailable or unreadable.")
    if host == "claude":
        validate_claude_mod(root, manifest)
    try:
        digest = SESSION_CONTEXT.instructions_digest(root)
    except OSError as error:
        raise RefreshError("plugin_digest_missing", f"The installed {host} plugin instruction digest could not be read.") from error
    if not isinstance(digest, str) or not digest:
        raise RefreshError("plugin_digest_missing", f"The installed {host} plugin instruction digest is missing.")
    return {"digest": digest, "hooks": hashlib.sha256(hooks_bytes).hexdigest()}


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def rollout_turn_state(path: Path) -> str | None:
    """The latest turn's idle, aborted, or busy state, or None when the last record is missing or unreadable."""
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        start = max(0, size - ROLLOUT_TAIL_BYTES)
        stream.seek(max(0, start - 1))
        data = stream.read()
    if not data.endswith(b"\n"):
        return None
    lines = data.split(b"\n")
    if start:
        lines = lines[1:]
    lines = [line for line in lines if line.strip()]
    if not lines:
        return None
    for index, line in enumerate(reversed(lines)):
        try:
            record = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return "busy" if index else None
        if not isinstance(record, dict):
            return "busy" if index else None
        payload = record.get("payload")
        if record.get("type") != "event_msg" or not isinstance(payload, dict):
            continue
        match payload.get("type"):
            case "task_started":
                return "busy"
            case "task_complete":
                return "idle"
            case "turn_aborted":
                return "aborted"
    return "busy"


def rollout_idle(path: Path) -> bool:
    """True when the latest turn boundary in the Codex rollout tail is a completion or abort."""
    return rollout_turn_state(path) in ("idle", "aborted")


def held_rollouts(*, all_profiles: bool = False, strict: bool = False) -> dict[str, list[int]] | None:
    """The rollout files a live Codex process holds open, whatever their age; None when the process list is unreadable, and
    with `strict` also when the open files of a live Codex process are."""
    try:
        return processes.open_rollouts(processes.ProcessOs(), codex_home() / "sessions", all_profiles=all_profiles, strict=strict)
    except core.RefreshError:
        return None


def live_rollouts() -> dict[str, list[int]]:
    """Held rollouts across profiles, empty when the process list is unreadable."""
    return held_rollouts(all_profiles=True) or {}


def recent_rollouts(live: Container[str] = (), everything: bool = False) -> list[Path]:
    """Every Codex rollout file modified within ROLLOUT_RECENT_SECONDS, and every one whose resolved name is in `live`, or every
    one with `everything`; raises OSError when a folder is unreadable."""
    sessions = codex_home() / "sessions"
    errors: list[OSError] = []
    recent: list[Path] = []
    if not sessions.exists():
        return recent
    for folder, _, names in os.walk(sessions, onerror=errors.append):
        for name in names:
            if not (name.startswith("rollout-") and name.endswith(".jsonl")):
                continue
            path = Path(folder) / name
            try:
                modified = path.stat().st_mtime
            except FileNotFoundError:
                continue
            if everything or time.time() - modified <= ROLLOUT_RECENT_SECONDS or os.path.realpath(path) in live:
                recent.append(path)
    if errors:
        raise errors[0]
    return recent


def rollout_busy(path: Path, live: Container[str] = ()) -> bool:
    """True while a rollout file that was modified recently, or that a live process holds open, has not recorded the end of its turn."""
    try:
        recent = time.time() - path.stat().st_mtime <= ROLLOUT_RECENT_SECONDS
        return (recent or os.path.realpath(path) in live) and not rollout_idle(path)
    except OSError:
        return False


def rollout_open(path: Path) -> bool:
    """True until the rollout's own records show its turn ended, however long ago it was written; False when it cannot be read."""
    try:
        return not rollout_idle(path)
    except OSError:
        return False


def unfinished_rollouts(paths: Sequence[str]) -> list[str]:
    """The rollouts among `paths` whose turn may still be running. One whose session was closed in the middle of its turn
    never records an end, so it is dropped once no live process holds it open and its last write is older than
    ROLLOUT_RECENT_SECONDS, the rule of the install gate; while what the live processes hold is unknown, it stays. The
    processes are read only when no rollout was written recently, because the job asks on every pass."""
    open_paths = [path for path in paths if rollout_open(Path(path))]
    recent = [path for path in open_paths if rollout_busy(Path(path))]
    if recent or not open_paths:
        return recent
    held = held_rollouts(all_profiles=True, strict=True)
    return open_paths if held is None else [path for path in open_paths if rollout_busy(Path(path), held)]


def install_gate(host: str, ignore_env: bool = False, ended: Container[str] = ()) -> RefreshError | None:
    """Why a plugin install on `host` must wait, or None."""
    return codex_gate(ignore_env, ended) if host == "codex" else None


def codex_gate(ignore_env: bool = False, ended: Container[str] = (), *, all_profiles: bool = False) -> RefreshError | None:
    """Why a Codex update must wait, or None. For a CLI update, include live rollouts across profiles.

    The error's `details["rollouts"]` names every rollout that has not ended its turn and was modified recently or is held
    open by a live Codex process, and `details["holders"]` the pids that hold each such file open. A rollout named in `ended`,
    whose process the job ended, counts as idle while no live process holds it open. `ignore_env` skips the check of the
    caller's own Codex turn, for the detached helper that inherited the variables of a session that ended. When the process
    list cannot be read, no rollout can be ruled out by age or by its ended process, so every rollout that has not recorded
    the end of its turn is named in `details["rollouts"]` with `details["process_list_failed"]`."""
    discovered = held_rollouts(all_profiles=all_profiles)
    held = discovered or {}
    unreadable = discovered is None
    try:
        rollouts = recent_rollouts(held, everything=unreadable)
        if all_profiles:
            found = {os.path.realpath(path) for path in rollouts}
            rollouts.extend(Path(path) for path in held if path not in found)
        busy = [str(path) for path in rollouts
                if not rollout_idle(path) and not (not unreadable and str(path) in ended and os.path.realpath(path) not in held)]
    except Exception:
        busy = None
    if not ignore_env and any(name in os.environ for name in CODEX_TURN_ENV):
        return RefreshError("update_deferred_active_session", "This command runs inside a Codex turn.", {"rollouts": busy or [], "holders": held})
    if busy is None:
        return RefreshError("update_deferred_unknown_session_state", "The Codex session state could not be read.")
    if unreadable and (busy or all_profiles):
        return RefreshError("update_deferred_unknown_session_state", "The process list could not be read, so no Codex session with an unfinished turn can be ruled out.",
                            {"rollouts": busy, "process_list_failed": True})
    if busy:
        return RefreshError("codex_turn_in_progress", "A recent Codex session has a turn in progress.", {"rollouts": busy, "holders": held})
    return None


def run_install(host: str, plugin_id: str, context: dict, *, home_project_record: bool = False) -> RefreshError | None:
    """Refresh the plugin's marketplace at most once per run, then update the plugin.

    A Codex marketplace update and install run under the `codex-install` lock, so two install jobs never overlap and no
    session typing waits for one.
    """
    if host != "codex":
        return install_commands(host, plugin_id, context, home_project_record=home_project_record)
    with core.exclusive("codex-install", wait_seconds=CODEX_INSTALL_LOCK_WAIT_SECONDS):
        return install_commands(host, plugin_id, context)


def install_commands(host: str, plugin_id: str, context: dict, *, home_project_record: bool = False) -> RefreshError | None:
    """The marketplace refresh and plugin update of one host.

    The host gate is checked again right before each install command. A gate that fails is returned instead of
    raised and stays in `context`, so no further install runs on that host in this run.
    """
    marketplaces = context.setdefault("marketplaces_updated", {})

    def blocked() -> RefreshError | None:
        if not context.get("blocked"):
            extra = {"ended": context["ended"]} if context.get("ended") else {}
            context["blocked"] = install_gate(host, ignore_env=True, **extra) if context.get("ignore_env") else install_gate(host, **extra)
        return context["blocked"]

    def cli_gate() -> RefreshError | None:
        context["blocked"] = codex_gate(context.get("ignore_env", False), context.get("ended", ()), all_profiles=True)
        return context["blocked"]

    marketplace = plugin_id.partition("@")[2]
    if host == "codex" and marketplace in context.get("release_errors", {}):
        raise context["release_errors"][marketplace]
    if host == "codex" and "codex_cli" in context and context["codex_cli"] is None:
        if blocked():
            return context["blocked"]
        context["codex_cli"] = run_codex_update(gate=cli_gate)
        if context["blocked"]:
            return context["blocked"]
    cli = core.executable(host)
    if marketplace in marketplaces:
        if marketplaces[marketplace]:
            raise marketplaces[marketplace]
    else:
        if blocked():
            return context["blocked"]
        marketplaces[marketplace] = None
        try:
            core.run([cli, "plugin", "marketplace", "update" if host == "claude" else "upgrade", marketplace], timeout=core.HOST_COMMAND_TIMEOUT)
        except RefreshError as error:
            marketplaces[marketplace] = error
            raise
    if blocked():
        return context["blocked"]
    command = [cli, "plugin", "update" if host == "claude" else "add", plugin_id]
    if host == "claude" and home_project_record:
        for scope in ("user", "project"):
            try:
                core.run([*command, "--scope", scope], timeout=core.HOST_COMMAND_TIMEOUT, cwd=Path.home())
            except RefreshError as error:
                raise RefreshError(f"claude_{scope}_scope_update_failed", f"The Claude Code plugin update failed in the {scope} scope. {error.message}") from error
    else:
        core.run(command, timeout=core.HOST_COMMAND_TIMEOUT)
    return None


def hooks_digest(host: str, root: Path) -> str | None:
    """Hash every hook file the installed plugin loads, in load order; None when it has none or they cannot be read."""
    manifest_path = root / (".claude-plugin/plugin.json" if host == "claude" else ".codex-plugin/plugin.json")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        hooks_bytes, _ = check_hooks(host, root, strict=False, manifest=manifest)
    except (OSError, UnicodeError, ValueError, RefreshError):
        return None
    return hashlib.sha256(hooks_bytes).hexdigest() if hooks_bytes is not None else None


def bundle_digest(root: Path) -> str | None:
    """Hash every file of an installed plugin the way Codex scopes hook trust, skipping bytecode, virtual environments,
    and package metadata; None when the folder cannot be read."""
    digest = hashlib.sha256()
    try:
        for path in sorted(Path(root).rglob("*")):
            relative = path.relative_to(root)
            if (set(relative.parts) & BUNDLE_SKIPPED_DIRS or any(part.endswith(".egg-info") for part in relative.parts)
                    or path.suffix == ".pyc" or not path.is_file()):
                continue
            digest.update(relative.as_posix().encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    except OSError:
        return None
    return digest.hexdigest()


def codex_trust_reset(hooks_before: str | None, hooks_after: str | None, bundle_before: str | None,
                      bundle_after: str | None) -> bool:
    """Whether an install leaves Codex hook trust to redo: the hook definitions changed, or a plugin that has hooks
    changed any file, since Codex ties trust to the whole plugin."""
    return hooks_before != hooks_after or (hooks_after is not None and (bundle_before != bundle_after or bundle_after is None))
