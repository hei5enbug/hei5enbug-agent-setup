"""Read Orca status signals from Claude Code and Codex transcripts."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

import language_guard
from orca_placement_hook import orca_arguments
from required_checks_hook import git_subcommand, segments_of

NOT_A_PROMPT = (
    "<task-notification", "<local-command-", "<system-reminder", "<environment_context", "<user_instructions",
    "<turn_aborted", "# AGENTS.md instructions",
)
GIT_CHANGES = frozenset({"checkout", "switch", "commit", "branch"})
CODEX_GIT = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?(commit|checkout|switch|branch)\b")
CODEX_COMMAND = re.compile(r'\bcmd"?\s*:\s*"((?:[^"\\]|\\.)*)"')
ASSISTANT_ENTRY = re.compile(rb'"type": ?"assistant"')
USER_ENTRY = re.compile(rb'"type": ?"user"')
RESPONSE_ITEM = re.compile(rb'"type": ?"response_item"')
TOOL_RESULT_BLOCK = re.compile(rb'"type": ?"tool_result"')


@dataclass
class Turn:
    """What one turn, from a real user prompt to the next, did that the Stop reminders judge."""

    commit: bool = False
    rename: bool = False
    tools: bool = False
    git_change: bool = False


def is_real_prompt(entry: dict, message: dict) -> bool:
    if entry.get("isMeta") or entry.get("isSidechain"):
        return False
    content = message.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        blocks = [block for block in content if isinstance(block, dict)]
        if any(block.get("type") == "tool_result" for block in blocks):
            return False
        text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
        if not text and not blocks:
            return False
    else:
        return False
    return not text.lstrip().startswith(NOT_A_PROMPT)


def command_signals(command: str, turn: Turn) -> None:
    for tokens in segments_of(command):
        arguments = orca_arguments(tokens)
        if arguments is not None:
            if [token for token in arguments if not token.startswith("-")][:2] == ["terminal", "rename"]:
                turn.rename = True
            continue
        subcommand = git_subcommand(tokens)
        turn.commit = turn.commit or subcommand == "commit"
        turn.git_change = turn.git_change or subcommand in GIT_CHANGES


def tool_signals(block: dict, turn: Turn) -> None:
    turn.tools = True
    tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
    if block.get("name") == "Bash" and isinstance(tool_input.get("command"), str):
        command_signals(tool_input["command"], turn)


def codex_call_text(payload: dict) -> str:
    """Return the script or argument text of a Codex tool call, in which its commands appear as plain text."""
    for name in ("arguments", "input"):
        if isinstance(payload.get(name), str):
            return payload[name]
    action = payload.get("action")
    return json.dumps(action) if isinstance(action, dict) else ""


def codex_commands(text: str) -> list[str]:
    """Return the shell commands a Codex call text passes as double-quoted `cmd` string literals, decoded."""
    commands = []
    for literal in CODEX_COMMAND.findall(text):
        body = re.sub(r"\\(.)", lambda match: "'" if match[1] == "'" else match[0], literal)
        try:
            commands.append(json.loads(f'"{body}"'))
        except ValueError:
            continue
    return commands


def codex_signals(payload: dict, turns: list[Turn]) -> None:
    if payload.get("type") == "message":
        if payload.get("role") == "user":
            content = payload.get("content")
            blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
            text = "".join(block.get("text", "") for block in blocks if block.get("type") == "input_text")
            if text.strip() and not text.lstrip().startswith(NOT_A_PROMPT):
                turns.append(Turn())
        return
    if not language_guard.is_codex_call(payload):
        return
    if not turns:
        turns.append(Turn())
    turn, text = turns[-1], codex_call_text(payload)
    turn.tools = True
    commit = CODEX_GIT.findall(text)
    turn.commit = turn.commit or "commit" in commit
    turn.git_change = turn.git_change or bool(commit)
    if not turn.rename:
        renames = Turn()
        for command in codex_commands(text):
            command_signals(command, renames)
        turn.rename = renames.rename


def read_turns(path: str) -> list[Turn]:
    """Return the turns of a Claude Code transcript or a Codex rollout in order; a turn starts at each real user prompt."""
    turns: list[Turn] = []
    with open(path, "rb") as stream:
        for line in stream:
            codex = RESPONSE_ITEM.search(line) is not None
            if not codex and not ASSISTANT_ENTRY.search(line) and (not USER_ENTRY.search(line) or TOOL_RESULT_BLOCK.search(line)):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if codex:
                payload = entry.get("payload") if isinstance(entry, dict) else None
                if isinstance(payload, dict):
                    codex_signals(payload, turns)
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(message, dict) or entry.get("isSidechain"):
                continue
            if entry.get("type") == "user":
                if is_real_prompt(entry, message):
                    turns.append(Turn())
                continue
            if not turns:
                turns.append(Turn())
            turn = turns[-1]
            content = message.get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    tool_signals(block, turn)
    return turns
