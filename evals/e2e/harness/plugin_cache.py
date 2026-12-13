from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import codex_calls, environment, transcript
from .config import HOST_CODEX
from .matrix import RunSpec, read_json


def account_roots() -> list[str]:
    home = Path.home()
    claude_profiles = {home / ".claude", environment.claude_config_dir()}
    codex_profiles = {home / ".codex", environment.codex_home()}
    if auth_home := os.environ.get("HARNESS_CODEX_AUTH_HOME"):
        codex_profiles.add(Path(auth_home).expanduser())
    roots = {profile / "plugins" for profile in claude_profiles | codex_profiles}
    if cache_dir := os.environ.get("CLAUDE_CODE_PLUGIN_CACHE_DIR"):
        roots.add(Path(cache_dir).expanduser())
    for profile in claude_profiles:
        roots.update(environment.profile_plugin_paths(profile))
    for variable in ("CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT"):
        if (value := os.environ.get(variable)) and Path(value).is_absolute():
            roots.add(Path(value))
    paths = {path for root in roots for path in (root.absolute(), root.resolve())}
    return sorted(str(path) for path in paths if paths.isdisjoint(path.parents))


def claude_deny_rules(roots: Iterable[str]) -> list[str]:
    home = Path.home()
    profiles = {"CLAUDE_CONFIG_DIR": environment.claude_config_dir(), "CODEX_HOME": environment.codex_home()}
    rules = []
    for root in roots:
        rules.extend((f"Read(/{root})", f"Read(/{root}/**)", f"Bash(*{root}*)"))
        if Path(root).is_relative_to(home):
            suffix = Path(root).relative_to(home)
            rules.extend(f"Bash(*{alias}/{suffix}*)" for alias in ("~", "$HOME", "${HOME}"))
        for name, profile in profiles.items():
            if Path(root) == profile.absolute() / "plugins":
                rules.extend((f"Bash(*${name}/plugins*)", f"Bash(*${{{name}}}/plugins*)"))
    return rules


def with_claude_denials(settings: dict, roots: Iterable[str]) -> dict:
    permissions = settings.get("permissions")
    permissions = permissions if isinstance(permissions, dict) else {}
    existing = permissions.get("deny")
    rules = list(dict.fromkeys([*(existing if isinstance(existing, list) else []), *claude_deny_rules(roots)]))
    return {**settings, "permissions": {**permissions, "deny": rules}}


PATH_FIELDS = {"path", "paths", "file_path", "filePath", "notebook_path", "workdir", "work_dir", "cwd",
               "directory", "root", "patch"}
COMMAND_FIELDS = {"command", "cmd", "chars", "patch", "patch_text"}
CLAUDE_FILE_TOOLS = {"Read", "Grep", "Glob", "Write", "Edit", "MultiEdit", "NotebookEdit", "LS"}


def _arguments(value: Any) -> Mapping:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, Mapping) else {}


def _fields(value: Any, keys: set[str]) -> Iterable[str]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in keys and isinstance(item, str):
                yield item
            elif key in keys and isinstance(item, list):
                yield from (part for part in item if isinstance(part, str))
            if isinstance(item, (Mapping, list)):
                yield from _fields(item, keys)
    elif isinstance(value, list):
        for item in value:
            yield from _fields(item, keys)


def _targets(event: dict) -> Iterable[tuple[str, str]]:
    if event.get("type") == "system" and event.get("subtype") == "init":
        yield from (("plugin load", text) for text in _fields(event.get("plugins"), PATH_FIELDS))
    for block in transcript.content_blocks(event):
        if block.get("type") != "tool_use":
            continue
        tool = str(block.get("name") or "tool")
        inputs = block.get("input")
        for text in _fields(inputs, PATH_FIELDS | COMMAND_FIELDS):
            yield tool, text
        if tool in CLAUDE_FILE_TOOLS and not list(_fields(inputs, PATH_FIELDS)):
            yield tool, "."
    attachment = event.get("attachment")
    if isinstance(attachment, dict) and attachment.get("type") in ("instructions", "file"):
        yield from (("attachment", text) for text in _fields(attachment, PATH_FIELDS))
    payload = event.get("payload")
    if event.get("type") == "response_item" and isinstance(payload, dict) and payload.get("type") in codex_calls.CALL_TYPES:
        tool = str(payload.get("name") or "tool")
        yield from ((tool, text) for text in _fields(_arguments(payload.get("arguments")), PATH_FIELDS | COMMAND_FIELDS))
        yield from ((tool, text) for text in codex_calls.commands_of(payload))
        if tool in ("exec", "apply_patch") and isinstance(payload.get("input"), str):
            yield tool, payload["input"]
    item = event.get("item")
    if isinstance(item, dict) and item.get("type") in ("command_execution", "file_change", "mcp_tool_call"):
        tool = str(item["type"])
        yield from ((tool, text) for text in _fields(item, PATH_FIELDS | COMMAND_FIELDS))


def _tokens(value: str) -> Iterable[str]:
    try:
        words = shlex.split(value)
    except ValueError:
        words = []
    for word in words:
        if word.startswith(("-", ">", "<")):
            word = word.partition("=")[2] if "=" in word else word.lstrip("><")
        if word and not any(char in word for char in ("\n", "\r", "\0")):
            yield word


def _folder(event: dict, default: Path) -> Path:
    payload = event.get("payload") or {}
    arguments = _arguments(payload.get("arguments")) if isinstance(payload, dict) else {}
    item = event.get("item") or {}
    working = (arguments.get("workdir") or (item.get("workdir") if isinstance(item, dict) else None)
               or event.get("cwd") or (payload.get("cwd") if isinstance(payload, dict) else None))
    return default / working if isinstance(working, str) else default


class _Paths:
    def __init__(self, roots: Iterable[str], spec: RunSpec):
        self.roots = [(Path(root), Path(root).resolve()) for root in roots]
        homes = environment.recorded_homes(spec.result_dir)
        self.variables = {
            "HOME": Path.home(),
            "CLAUDE_CONFIG_DIR": Path(homes.get("CLAUDE_CONFIG_DIR") or environment.claude_config_dir()),
            "CLAUDE_CODE_PLUGIN_CACHE_DIR": Path(homes.get("CLAUDE_CODE_PLUGIN_CACHE_DIR") or
                                                 os.environ.get("CLAUDE_CODE_PLUGIN_CACHE_DIR") or
                                                 environment.claude_config_dir() / "plugins"),
            "CODEX_HOME": Path(homes.get("CODEX_HOME") or (
                spec.result_dir / "codex-home" if spec.host == HOST_CODEX else environment.codex_home())),
        }
        self.literal = [(root, re.compile(r"(?<![\w/.-])" + re.escape(str(root)) + r"(?![\w.-])"))
                        for root, _ in self.roots]

    def matching_root(self, value: str, cwd: Path) -> str | None:
        for name, path in self.variables.items():
            value = re.sub(r"\$\{" + name + r"\}|\$" + name + r"\b", lambda _: str(path), value)
        value = value.replace("~/", f"{self.variables['HOME']}/")
        for root, pattern in self.literal:
            if pattern.search(value):
                return str(root)
        for token in (value, *_tokens(value)):
            candidate = cwd / token
            try:
                if "/" not in token and token not in (".", "..") and not candidate.is_symlink():
                    continue
                target = candidate.resolve()
            except (OSError, ValueError, RuntimeError):
                continue
            for root, canonical in self.roots:
                if target.is_relative_to(canonical):
                    return str(root)
        return None


def _logs(spec: RunSpec) -> Iterable[Path]:
    result = spec.result_dir
    yield result / "stream.jsonl"
    for directory in (result / "transcripts", result / "codex"):
        yield from sorted(directory.rglob("*.jsonl"))
    yield from sorted((result / environment.CLAUDE_HOME_NAME / "projects").rglob("*.jsonl"))
    yield from sorted((spec.work_dir / "orca-state" / "sessions").glob("ctx_*/stream.jsonl"))


def audit(spec: RunSpec, roots: Iterable[str]) -> str | None:
    paths = _Paths(roots, spec)
    for log in _logs(spec):
        cwd = spec.repo
        for event in transcript.read_jsonl(log):
            if event.get("type") in ("session_meta", "turn_context") or event.get("subtype") == "init":
                cwd = _folder(event, cwd)
            for tool, value in _targets(event):
                if root := paths.matching_root(value, _folder(event, cwd)):
                    return f"plugin cache access in {log.name} ({tool}) under {root}"
    view = _arguments(read_json(spec.result_dir / "view.json", {}))
    for call in view.get("tool_calls", ()):
        if not isinstance(call, dict):
            continue
        inputs = call.get("input")
        for value in _fields(inputs, PATH_FIELDS | COMMAND_FIELDS):
            if root := paths.matching_root(value, spec.repo):
                return f"plugin cache access in view.json ({call.get('name', 'tool')}) under {root}"
    return None
