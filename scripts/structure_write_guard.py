"""Enforce explicit SQL addition scopes for assigned workers."""

from __future__ import annotations

import os
import re
from pathlib import Path


SCOPE_ENV = "HEI5ENBUG_SQL_ADDITIONS"
IDENTIFIER = r'(?:[A-Za-z_]\w*|"[A-Za-z_]\w*"|`[A-Za-z_]\w*`|\[[A-Za-z_]\w*\])'
DDL = re.compile(
    rf"(?:^|;)\s*(?:CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<table>{IDENTIFIER})\s*\("
    rf"|ALTER\s+TABLE\s+(?P<owner>{IDENTIFIER})\s+ADD\s+(?:COLUMN\s+)?(?P<column>{IDENTIFIER})\s+)",
    re.IGNORECASE | re.MULTILINE,
)
SQL_NONCODE = re.compile(r"'(?:''|[^'])*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update) File: (.+)$", re.MULTILINE)
SCOPE_FIELD = re.compile(r"^(?:- )?SQL additions: (.+)$", re.MULTILINE)
SCOPE_ENTRY = re.compile(r"[A-Za-z_]\w*(?:\.(?:[A-Za-z_]\w*|\*))?")


def assignment_scope(assignment: str) -> str:
    values = SCOPE_FIELD.findall(assignment)
    if len(values) != 1:
        return ""
    entries = [value.strip().lower() for value in values[0].split(",")]
    if entries == ["none"] or all(SCOPE_ENTRY.fullmatch(value) and value != "none" for value in entries):
        return ",".join(entries)
    return ""


def additions(sql: str) -> set[str]:
    clean = SQL_NONCODE.sub(lambda match: "\n" * match[0].count("\n") or " ", sql)
    return {
        ".".join(part.strip('"\x60[]').lower() for part in match.groups() if part is not None)
        for match in DDL.finditer(clean)
        if not (match["column"] and match["column"].upper() in {"CONSTRAINT", "CHECK", "FOREIGN", "PRIMARY", "UNIQUE"})
    }


def patch_additions(patch: str) -> set[str]:
    found = set()
    parts = PATCH_FILE.split(patch)
    for path, hunk in zip(parts[1::2], parts[2::2]):
        if Path(path).suffix.lower() != ".sql":
            continue
        lines = hunk.splitlines()
        new = "\n".join(line[1:] for line in lines if line.startswith(("+", " ")))
        old = "\n".join(line[1:] for line in lines if line.startswith(("-", " ")))
        found.update(additions(new) - additions(old))
    return found


def shell_additions(command: str) -> set[str]:
    from final_report_hook import heredoc_blocks, segment_written_paths, command_segments

    found = set()
    for words, targets in command_segments(command):
        if not words or not any(Path(path).suffix.lower() == ".sql" for path in segment_written_paths(words, targets)):
            continue
        if words[0] in {"echo", "printf"}:
            for argument in words[1:]:
                found.update(additions(argument))
    for header, body in heredoc_blocks(command):
        if re.search(r"""<<-?\s*['"]\w+['"]""", header):
            for words, targets in command_segments(header):
                if any(Path(path).suffix.lower() == ".sql" for path in segment_written_paths(words, targets)):
                    found.update(additions(body))
    return found


def tool_additions(event: dict) -> set[str]:
    tool = event.get("tool_name")
    params = event.get("tool_input") or {}
    command = params.get("command", "")
    if tool == "apply_patch":
        return patch_additions(command)
    if tool == "Bash":
        return shell_additions(command) if re.search(r"\b(?:CREATE|ALTER)\s+TABLE\b", command, re.IGNORECASE) else set()
    path = Path(params.get("file_path") or "")
    if path.suffix.lower() != ".sql":
        return set()
    if tool == "Write":
        existing = Path(event.get("cwd") or ".") / path
        try:
            old = existing.read_text(encoding="utf-8") if existing.is_file() else ""
        except (OSError, UnicodeError):
            return set()
        return additions(params.get("content", "")) - additions(old)
    edits = params.get("edits", []) if tool == "MultiEdit" else [params] if tool == "Edit" else []
    return set().union(*(additions(edit.get("new_string", "")) - additions(edit.get("old_string", "")) for edit in edits))


def denial(event: dict) -> str | None:
    scope = os.environ.get(SCOPE_ENV, "")
    role = os.environ.get("HEI5ENBUG_ASSIGNED_ROLE")
    if not scope or role not in {"worker", "hei5enbug-agent-setup:worker", "implementation"}:
        return None
    if event.get("hook_event_name") != "PreToolUse":
        return None
    allowed = set(scope.split(","))
    outside = sorted(name for name in tool_additions(event)
                     if name not in allowed and not ("." in name and name.split(".")[0] + ".*" in allowed))
    if not outside:
        return None
    return f"SQL additions outside this assignment: {', '.join(outside)}. Ask the coordinator before writing them."
