"""Skill grants of the approval guard: the declaration a plugin ships, the `grant` and `link` commands, the transcript
evidence that a skill started, and the lookup of the declared entry a write or MCP call matches.

A plugin ships `approval-grants.json` at its root; only a plugin cache counts, because installed plugin code is what the
guard protects from the agent. The `grant` command is decided by the PreToolUse hook, which knows the session, the
event's agent and the transcript; the command itself only prints the report the hook stored. Grants live in the
session's own state file, and `approval_state.held_grants` adds a linked parent session's grants.
"""
import hashlib
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path
from dataclasses import replace
from typing import Mapping, NamedTuple, Optional

import approval_state
from approval_state_declared import grant_values, keep_verdict, match_command, match_mcp, merge_grants
from approval_state_entries import Entry, _no_duplicate_keys, rules_of
from guard_paths import _resolved
from guard_proof import _plugin_cache_dirs
from guard_self import GUARD_ENTRY, RequestParser
from guard_shell import PYTHON, ParseError, strip_prefix, tokenize

DECLARATION = "approval-grants.json"
NAME = re.compile(r"[A-Za-z0-9._-]+")
TOOL_NAME = re.compile(r"mcp__[A-Za-z0-9_-]+?__[A-Za-z0-9_.-]+")
COMMAND_NAME = re.compile(r"<command-name>/?([A-Za-z0-9._:-]+)</command-name>")
TYPED_COMMAND = re.compile(
    r"\s*(?:<command-message>[^<]*</command-message>\s*)?<command-name>/?[A-Za-z0-9._:-]+</command-name>"
    r"(?:\s*<command-args>[^<]*</command-args>)?\s*")
SHELL_EXPANSION = re.compile(r"[`$]|<\(|>\(")
ENTRY_KEYS = frozenset({"command", "tool", "arguments", "never", "destructive", "extra_options"})
VERBS = ("grant", "link", "plan")
PARENT_SESSION_ENV = "HEI5ENBUG_PARENT_SESSION"
SKILL_SPEC = re.compile(r"[A-Za-z0-9._-]+(?::[A-Za-z0-9._-]+)?")
REPORT_LIMIT = 60


class Invocation(NamedTuple):
    verb: str
    skill: str = ""
    values: Mapping = {}
    error: str = ""
    entries: tuple = ()


class Verdict(NamedTuple):
    allow: bool
    reason: str


def split_skill(spec: str) -> tuple:
    """(plugin or None, skill) of `skill` or `plugin:skill`."""
    plugin, separator, skill = spec.rpartition(":")
    return (plugin or None, skill) if separator else (None, spec)


def entry_from_json(label: str, raw) -> Entry:
    """The entry a declaration object describes; ValueError names what is wrong."""
    if not isinstance(raw, dict) or set(raw) - ENTRY_KEYS:
        raise ValueError(
            "an entry that is not an object with only command, tool, arguments, never, destructive, extra_options")
    command, tool = raw.get("command"), raw.get("tool")
    if (command is None) == (tool is None):
        raise ValueError("an entry needs exactly one of command and tool")
    if command is not None and (not isinstance(command, str) or not command.strip() or "arguments" in raw):
        raise ValueError("a command entry needs a command text and takes no arguments")
    if tool is not None and not (isinstance(tool, str) and TOOL_NAME.fullmatch(tool)):
        raise ValueError("a tool entry names the full mcp__<server>__<tool>")
    arguments, never, destructive = raw.get("arguments", {}), raw.get("never", {}), raw.get("destructive", False)
    if not isinstance(arguments, dict) or not isinstance(destructive, bool) or not isinstance(never, dict):
        raise ValueError("arguments and never are objects and destructive is true or false")
    extra_options = raw.get("extra_options", True)
    if not isinstance(extra_options, bool) or (tool is not None and "extra_options" in raw):
        raise ValueError("extra_options is true or false and belongs to a command entry")
    if any(not isinstance(name, str) or not isinstance(values, list) or not all(isinstance(v, str) for v in values)
           for name, values in never.items()):
        raise ValueError("never maps a placeholder name to a list of values")
    return Entry(label, command=command, tool=tool, arguments=arguments,
                 never={name: tuple(values) for name, values in never.items()}, destructive=destructive,
                 extra_options=extra_options)


def entry_to_json(entry: Entry) -> dict:
    raw: dict = {"command": entry.command} if entry.command is not None else {
        "tool": entry.tool, "arguments": dict(entry.arguments)}
    if entry.never:
        raw["never"] = {name: list(values) for name, values in entry.never.items()}
    if not entry.extra_options:
        raw["extra_options"] = False
    return {**raw, "destructive": True} if entry.destructive else raw


def read_declaration(path: Path) -> dict:
    """The raw entries of each declared skill; the whole file is refused when its layout is wrong."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{DECLARATION} cannot be read: {type(error).__name__}") from None
    skills = data.get("skills") if isinstance(data, dict) and set(data) == {"skills"} else None
    if not isinstance(skills, dict) or any(
            not NAME.fullmatch(name) or not isinstance(body, dict) or set(body) != {"entries"}
            or not isinstance(body["entries"], list) for name, body in skills.items()):
        raise ValueError(f'{DECLARATION} must be {{"skills": {{"<skill>": {{"entries": [...]}}}}}}')
    return {name: body["entries"] for name, body in skills.items()}


def _installed_paths(cache: Path) -> dict:
    """{(marketplace, plugin): install path} from the `installed_plugins.json` beside a cache, which names the version the
    host loads; a missing or unreadable file lists nothing."""
    try:
        listed = json.loads((cache.parent / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins")
    except (OSError, ValueError, AttributeError):
        return {}
    paths: dict = {}
    for key, records in listed.items() if isinstance(listed, dict) else ():
        name, _, marketplace = key.partition("@") if isinstance(key, str) else ("", "", "")
        for record in records if isinstance(records, list) else ():
            if isinstance(record, dict) and isinstance(record.get("installPath"), str) and name and marketplace:
                paths[(marketplace, name)] = Path(record["installPath"])
    return paths


def _claude_cache() -> Path:
    """The plugin cache of the Claude Code installation this session runs on, whose `installed_plugins.json` names the
    versions it loads."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    return Path(os.path.abspath(Path(base) / "plugins" / "cache"))


def declaration_files(plugin: Optional[str]) -> list:
    """(plugin name, declaration path) of each plugin that ships a declaration, limited to one plugin when it is named. The
    version is the install path that the running Claude Code installation's `installed_plugins.json` lists, so a
    rolled-back plugin uses its older declaration and a plugin that file does not list has none. A file that resolves
    outside the plugin caches is skipped."""
    caches = _plugin_cache_dirs()
    found: dict = {}
    for key, install in _installed_paths(_claude_cache()).items():
        if plugin in (None, key[1]):
            found[key] = install / DECLARATION
    inside = [root.resolve() for root in caches]
    return [(key[1], path) for key, path in sorted(found.items())
            if path.is_file() and any(root in path.resolve().parents for root in inside)]


def declared_entries(plugin: Optional[str], skill: str) -> tuple:
    """(plugin name, raw entries) of the one installed plugin whose declaration names the skill; ValueError otherwise."""
    matches = []
    for name, path in declaration_files(plugin):
        try:
            entries = read_declaration(path).get(skill)
        except ValueError:
            if plugin:
                raise
            continue
        if entries is not None:
            matches.append((name, entries))
    if not matches:
        raise ValueError(f"no installed plugin has a {DECLARATION} that declares the skill {skill}")
    if len({name for name, _ in matches}) > 1:
        raise ValueError(f"more than one installed plugin declares the skill {skill}; name it as plugin:skill")
    return matches[0]


def started_skills(transcript) -> set:
    """The skills the main thread of a Claude Code transcript started: a command the user typed or a Skill tool call."""
    started = set()
    try:
        with open(transcript, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if '"Skill"' not in line and "<command-name>" not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                started.update(_started_in(record))
    except (OSError, TypeError, ValueError):
        return set()
    return started


def _started_in(record) -> list:
    if not isinstance(record, dict) or record.get("isSidechain") is True:
        return []
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if record.get("type") == "user" and isinstance(content, str) and not record.get("isMeta"):
        return COMMAND_NAME.findall(content) if TYPED_COMMAND.fullmatch(content) else []
    if record.get("type") == "assistant" and isinstance(content, list):
        return [item["input"]["skill"] for item in content
                if isinstance(item, dict) and item.get("type") == "tool_use" and item.get("name") == "Skill"
                and isinstance(item.get("input"), dict) and isinstance(item["input"].get("skill"), str)]
    return []


def start_evidence(transcript, plugin: Optional[str], skill: str) -> Optional[str]:
    """The plugin the transcript's start of the skill names ("" when it names none), or None without a start."""
    for spec in sorted(started_skills(transcript)):
        started_plugin, started_skill = split_skill(spec)
        if started_skill == skill and (plugin is None or started_plugin in (None, plugin)):
            return plugin or started_plugin or ""
    return None


def _parse(verb: str, args: list) -> Invocation:
    parser = RequestParser(add_help=False, allow_abbrev=False)
    if verb in ("grant", "plan"):
        parser.add_argument("--skill", required=True)
    if verb == "grant":
        parser.add_argument("--value", action="append", default=[])
    if verb == "plan":
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--entries")
        group.add_argument("--end", action="store_true")
    parsed = parser.parse_args(args)
    if verb == "link":
        return Invocation("link")
    if not SKILL_SPEC.fullmatch(parsed.skill):
        raise ValueError("--skill names one skill, as <skill> or <plugin>:<skill>")
    if verb == "plan":
        if not split_skill(parsed.skill)[0]:
            raise ValueError("A plan requires --skill <plugin>:<skill>")
        if parsed.end:
            return Invocation(verb, parsed.skill)
        raws = json.loads(parsed.entries, object_pairs_hook=_no_duplicate_keys)
        if not isinstance(raws, list) or not raws:
            raise ValueError("--entries requires a non-empty JSON array")
        entries = tuple(entry_from_json(parsed.skill, raw) for raw in raws)
        for entry in entries:
            rules_of(entry)
            if entry.command:
                shlex.split(entry.command)
        return Invocation(verb, parsed.skill, entries=entries)
    values: dict = {}
    for item in parsed.value:
        name, separator, value = item.partition("=")
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError("--value takes name=value")
        values[name] = [*values.get(name, []), value]
    return Invocation("grant", parsed.skill, values)


def invocation(command: str, cwd: str) -> Optional[Invocation]:
    """Parse a direct grant, plan or link command and report invalid arguments."""
    if SHELL_EXPANSION.search(command):
        return None
    try:
        segments = tokenize(command)
        if len(segments) != 1 or segments[0].redirects:
            return None
        words, assignments = strip_prefix(segments[0].words)
        if assignments or words != segments[0].words or len(words) < 3 or not PYTHON.fullmatch(os.path.basename(words[0])):
            return None
        if _resolved(words[1], cwd) != GUARD_ENTRY or words[2] not in VERBS:
            return None
    except ParseError:
        return None
    try:
        return _parse(words[2], words[3:])
    except ValueError as error:
        return Invocation(words[2], error=str(error))


def parent_link(environ) -> Optional[str]:
    """The HEI5ENBUG_PARENT_SESSION value for this session: the inherited one, else this session's own."""
    existing = environ.get(PARENT_SESSION_ENV)
    if existing:
        return existing
    claude_id = environ.get("CLAUDE_CODE_SESSION_ID")
    if environ.get("CLAUDECODE") and claude_id:
        return f"claude:{claude_id}"
    codex_id = environ.get("CODEX_SESSION_ID") or environ.get("CODEX_THREAD_ID")
    return f"codex:{codex_id}" if codex_id else None


def _describe(raw) -> str:
    text = raw.get("command") or raw.get("tool") if isinstance(raw, dict) else None
    return approval_state.redact(str(text))[:REPORT_LIMIT] if text else "an entry"


def _report(label: str, kept: list, ignored: list, accepted: Mapping, refused: tuple) -> str:
    lines = [f"Recorded the grant of {label} for this session: {len(kept)} entries kept, {len(ignored)} ignored."]
    lines += [f"Ignored entry {index}: {text} ({reason})" for index, text, reason in ignored]
    for name, values in sorted(accepted.items()):
        lines.append(f"Granted {name}: " + ", ".join(values))
    lines += [f"Refused {name}={value}: {reason}" for name, value, reason in refused]
    return "\n".join(lines)


def _keep(label: str, raws: list, cwd: str) -> tuple:
    kept, ignored = [], []
    for index, raw in enumerate(raws, 1):
        try:
            entry = entry_from_json(label, raw)
        except ValueError as error:
            ignored.append((index, _describe(raw), str(error)))
            continue
        verdict = keep_verdict(entry, cwd)
        if verdict.kept:
            kept.append(entry)
        else:
            ignored.append((index, _describe(raw), verdict.reason))
    return kept, ignored


def denial(host: str, session, event: Mapping) -> Optional[str]:
    """Why this event may not grant, or None. The grant works only on Claude Code, whose transcript shows the start."""
    if host != "claude":
        return "A skill grant works on Claude Code only, because it needs the main session's transcript."
    if approval_state.session_key(session) is None:
        return "The session is unknown, so a grant cannot be recorded."
    if approval_state.parent_session() or event.get("agent_id"):
        return "Only the main session can grant; a subagent, a worker, or a child session cannot."
    return None


def _has_once(entry: Entry) -> bool:
    try:
        return bool({"once_key", "once_id"} & set(rules_of(entry)))
    except ValueError:
        return True


def _once_entries(entries: list) -> list:
    kept = []
    for entry in entries:
        try:
            rules = rules_of(entry)
        except ValueError:
            continue
        if "once_key" not in rules or not rules["once_key"].grant:
            continue
        if any(rule.grant and name not in {"once_key", "once_id"} for name, rule in rules.items()):
            continue
        if entry.destructive != bool(rules.get("once_id") and rules["once_id"].grant):
            continue
        kept.append(entry if entry.is_mcp else replace(entry, extra_options=False))
    return kept


def _read_events(path: object) -> list:
    if not isinstance(path, str) or not path:
        return []
    try:
        with open(path, encoding="utf-8") as stream:
            rows = [json.loads(line) for line in stream if line.strip()]
    except (OSError, ValueError):
        return []
    return rows if all(isinstance(row, dict) for row in rows) else []


def _host_read(row: dict, session: str) -> Optional[tuple]:
    payload = row.get("payload")
    if row.get("type") != "event_msg" or not isinstance(payload, dict):
        return None
    item = payload.get("item")
    if (payload.get("type") != "item_completed" or payload.get("thread_id") != session
            or not isinstance(item, dict) or item.get("type") != "CommandExecution"
            or item.get("status") != "completed" or type(item.get("exit_code")) is not int or item["exit_code"] != 0):
        return None
    command = item.get("command")
    if not isinstance(command, list) or len(command) != 3 or command[:2] != ["/bin/zsh", "-lc"]:
        return None
    try:
        words = shlex.split(command[2])
    except (ValueError, TypeError):
        return None
    if len(words) != 2 or words[0] != "cat" or not Path(words[1]).is_absolute():
        return None
    return Path(words[1]), item.get("aggregated_output")


def _codex_loaded(rows: list, path: Path, session: str) -> bool:
    calls = {}
    try:
        expected = path.read_text(encoding="utf-8")
    except OSError:
        return False
    for row in rows:
        if row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary"):
            continue
        if (observed := _host_read(row, session)) is not None and observed == (path, expected):
            return True
        if row.get("type") != "response_item" or not isinstance(row.get("payload"), dict):
            continue
        item = row["payload"]
        call_id = item.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            continue
        if item.get("type") == "function_call" and item.get("name") == "exec_command":
            try:
                arguments = json.loads(item.get("arguments", ""))
                words = shlex.split(arguments.get("cmd", ""))
            except (ValueError, TypeError, AttributeError):
                continue
            if len(words) == 2 and words[0] == "cat" and Path(words[1]) == path:
                calls[call_id] = True
        elif item.get("type") == "function_call_output" and calls.pop(call_id, False):
            try:
                output = json.loads(item.get("output", ""))
            except (ValueError, TypeError):
                continue
            metadata = output.get("metadata") if isinstance(output, dict) else None
            if (not item.get("is_error") and isinstance(output, dict) and not output.get("error")
                    and not output.get("is_error") and isinstance(metadata, dict) and metadata.get("exit_code") == 0
                    and output.get("output") == expected):
                return True
    return False


def _codex_skill_path(rows: list, plugin: str, skill: str, session: str) -> Optional[Path]:
    cache = (Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "plugins" / "cache").resolve()
    found = set()
    for row in rows:
        if row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary"):
            continue
        try:
            observed = _host_read(row, session)
            item = row.get("payload")
            if observed is not None:
                path = observed[0]
            elif (row.get("type") == "response_item" and isinstance(item, dict)
                  and item.get("type") == "function_call" and item.get("name") == "exec_command"):
                words = shlex.split(json.loads(item.get("arguments", "")).get("cmd", ""))
                path = Path(words[1]) if len(words) == 2 and words[0] == "cat" else None
            else:
                continue
            parts = path.resolve().relative_to(cache).parts if path and path.is_absolute() else ()
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if (len(parts) == 6 and parts[1] == plugin and parts[3:] == ("skills", skill, "SKILL.md")
                and _codex_loaded(rows, path, session)):
            found.add(path.resolve())
    return next(iter(found)) if len(found) == 1 else None


def _valid_selection(question: object, answer: object, label: str, target: str, ids: list) -> bool:
    if not isinstance(question, str) or not isinstance(answer, str):
        return False
    if not re.search(r"(?<![\w.-])" + re.escape(label) + r"(?![\w.:-])", question):
        return False
    if not re.search(r"(?<![\w.-])" + re.escape(target) + r"(?![\w.-])", question):
        return False
    choices = {f"{target} 교체 승인", f"Approve {target} replacement"}
    choices |= {f"{target} 교체 승인 ({kind})" for kind in ("배포 포함", "배포 제외")}
    selected = re.sub(r" \((?:Recommended|추천|권장)\)$", "", answer)
    if selected not in choices:
        return False
    matches = re.findall(r"(?:삭제\s*ID|Delete\s+IDs?)\s*\[([^\]]*)\]", question, re.I)
    if len(matches) > 1 or (ids and not matches):
        return False
    parts = matches[0].split(",") if matches and matches[0].strip() else []
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", part.strip()) for part in parts):
        return False
    listed = [item.strip() for item in parts]
    return len(listed) == len(set(listed)) and set(ids) <= set(listed)


def _once_proof(host: str, event: Mapping, rows: list, label: str, target: str, ids: list) -> Optional[tuple]:
    from question_guard import codex_result, current_claude_turn, current_codex_turn, verified_exec_answer
    from reserved_cli_model import dialog_facts, json_object, user_prompt_of

    if not rows or approval_state.session_key(event.get("session_id")) is None:
        return None
    if host == "codex":
        meta = rows[0].get("payload") if rows[0].get("type") == "session_meta" else None
        if (not isinstance(meta, dict) or meta.get("id") != event.get("session_id")
                or meta.get("source") not in ("cli", "vscode")):
            return None
        turn, complete = current_codex_turn(rows)
    elif host == "claude":
        if (not any(row.get("sessionId") == event.get("session_id") for row in rows)
                or any(row.get("sessionId") not in (None, event.get("session_id")) for row in rows)):
            return None
        starts, success = {}, set()
        for row in rows:
            if row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary"):
                continue
            content = json_object(row.get("message")).get("content")
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                if row.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("name") == "Skill":
                    if json_object(block.get("input")).get("skill") == label:
                        starts[block.get("id")] = True
                elif row.get("type") == "user" and block.get("type") == "tool_result" and not block.get("is_error"):
                    success.add(block.get("tool_use_id"))
        if not set(starts) & success:
            return None
        turn, complete = current_claude_turn(rows)
    else:
        return None
    if not complete:
        return None
    pending = None
    result = None
    turn_id = next((row["payload"].get("turn_id") for row in reversed(rows)
                    if row.get("type") == "event_msg" and isinstance(row.get("payload"), dict)
                    and row["payload"].get("type") == "task_started"), None)
    for row in turn:
        if row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary"):
            continue
        if user_prompt_of(row):
            pending = result = None
        payload = row.get("payload")
        if row.get("type") == "event_msg" and isinstance(payload, dict) and payload.get("type") == "task_started":
            turn_id = payload.get("turn_id")
        if host == "codex" and turn_id and isinstance(payload, dict) and payload.get("turn_id") == turn_id:
            verified = verified_exec_answer(row)
            if verified:
                question = verified[1][0].get("question") if len(verified[1]) == 1 else None
                result = (verified[0], bool(re.search(r"\bCleanup only\b|정리만", question, re.I))) if (
                    _valid_selection(question, verified[1][0].get("answer"), label, target, ids)) else None
        for kind, call_id, data in dialog_facts(row):
            if not kind.startswith(host + "_") or not isinstance(call_id, str) or not call_id:
                continue
            if kind.endswith("_call"):
                questions = json_object(data).get("questions")
                pending = (call_id, questions) if isinstance(questions, list) and len(questions) == 1 else None
                result = None
            elif pending and pending[0] == call_id:
                if host == "codex" and codex_result(data)[0] != "answered":
                    pending = None
                    continue
                question = pending[1][0]
                if not isinstance(question, dict) or question.get("multiSelect") is True:
                    pending = None
                    continue
                answers = json_object(json_object(data).get("answers"))
                key = question.get("id") if host == "codex" else question.get("question")
                if not isinstance(key, str) or not key:
                    pending = None
                    continue
                choice = answers.get(key)
                choices = json_object(choice).get("answers") if host == "codex" else [choice]
                options = question.get("options")
                labels = [option.get("label") for option in options if isinstance(option, dict)] if isinstance(options, list) else []
                normalized = lambda value: re.sub(r" \((?:Recommended|추천|권장)\)$", "", value) if isinstance(value, str) else None
                if (set(answers) == {key} and isinstance(choices, list) and len(choices) == 1
                        and normalized(choices[0]) in [normalized(label) for label in labels]
                        and _valid_selection(question.get("question"), choices[0], label, target, ids)):
                    result = (call_id, bool(re.search(r"\bCleanup only\b|정리만", question["question"], re.I)))
                pending = None
    return result


def decide_once(host: str, event: Mapping, request: Invocation, cwd: str) -> Verdict:
    session = event.get("session_id")
    values = request.values
    if (host not in ("claude", "codex") or approval_state.session_key(session) is None
            or approval_state.parent_session() or event.get("agent_id")):
        return Verdict(False, "One-operation grants require a known main session; use ordinary approval.")
    if (set(values) - {"once_key", "once_id", "once_add"} or len(values.get("once_key", [])) != 1
            or ("once_add" in values and values["once_add"] != ["no"])):
        return Verdict(False, "Invalid one-operation grant values; use ordinary approval.")
    target, ids = values["once_key"][0], values.get("once_id", [])
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", target)
            or len(ids) != len(set(ids)) or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", item) for item in ids)
            or (values.get("once_add") == ["no"] and not ids)):
        return Verdict(False, "Invalid target or deletion IDs; use ordinary approval.")
    plugin, skill = split_skill(request.skill)
    if not plugin:
        return Verdict(False, "One-operation grants require plugin:skill; use ordinary approval.")
    try:
        rows = _read_events(event.get("transcript_path"))
        if host == "codex":
            skill_path = _codex_skill_path(rows, plugin, skill, session)
            if skill_path is None:
                raise ValueError("installed skill load is unavailable")
            plugin_root = skill_path.parents[2]
            declaration = plugin_root / DECLARATION
            if not declaration.resolve().is_relative_to(plugin_root):
                raise ValueError("declaration is outside the loaded plugin")
            raws = read_declaration(declaration).get(skill)
            if raws is None:
                raise ValueError("loaded plugin does not declare the skill")
            owner = plugin
        else:
            owner, raws = declared_entries(plugin, skill)
            candidates = [(name, path) for name, path in declaration_files(plugin) if name == owner]
            if len(candidates) != 1:
                raise ValueError("installed plugin identity is ambiguous")
            skill_path = candidates[0][1].parent / "skills" / skill / "SKILL.md"
            if not skill_path.is_file() or not skill_path.resolve().is_relative_to(candidates[0][1].parent.resolve()):
                raise ValueError("installed skill path is unavailable")
        label = f"{owner}:{skill}"
        proof = _once_proof(host, event, rows, label, target, ids)
        kept, ignored = _keep(label, raws, cwd)
        kept = _once_entries(kept)
        requested = {"once_key": [target], "once_id": ids}
        accepted = grant_values(kept, requested)
        if not proof or not kept or accepted.refused or accepted.accepted.get("once_key") != (target,):
            raise ValueError("approval, scope, or declaration could not be verified")
        if ids and set(accepted.accepted.get("once_id", ())) != set(ids):
            raise ValueError("deletion IDs could not be verified")
    except (ValueError, OSError) as error:
        return Verdict(False, f"One-operation grant denied: {error}; use ordinary approval.")
    digest = hashlib.sha256(proof[0].encode("utf-8")).hexdigest()
    record_key = f"{label}#once#{digest}"
    record = {"plugin": owner, "skill": skill, "at": time.time(), "entries": [entry_to_json(e) for e in kept],
              "values": {"once_key": [target], "once_id": ids,
                         "__once_used": ["add"] if values.get("once_add") == ["no"] or proof[1] else [], "__once_inflight": []},
              "report": f"Recorded one-operation grant for {label}, target {target}."}

    def register(data):
        if any(key.endswith("#once#" + digest) for key in data["grants"]):
            return False
        approval_state._expire_once_grants(data, label)
        data["grants"][record_key] = record
        return True
    if not approval_state._mutate(host, session, register):
        return Verdict(False, "That answer already granted an operation; use ordinary approval.")
    return Verdict(True, record["report"])


def decide_grant(host: str, event: Mapping, request: Invocation) -> Verdict:
    session, cwd = event.get("session_id"), event.get("cwd") if isinstance(event.get("cwd"), str) else os.getcwd()
    if any(name in request.values for name in ("once_key", "once_id", "once_add")):
        return decide_once(host, event, request, cwd)
    reason = denial(host, session, event)
    if reason:
        return Verdict(False, f"The grant of {request.skill} was denied and nothing was granted. {reason}")
    plugin, skill = split_skill(request.skill)
    hint = start_evidence(event.get("transcript_path"), plugin, skill)
    if hint is None:
        return Verdict(False, f"The grant of {request.skill} was denied and nothing was granted: the main session's "
                              "transcript shows no start of that skill, by a typed command or a Skill tool call.")
    try:
        owner, raws = declared_entries(plugin or hint or None, skill)
    except ValueError as error:
        return Verdict(False, f"The grant of {request.skill} was denied and nothing was granted: {error}.")
    label = f"{owner}:{skill}"
    kept, ignored = _keep(label, raws, cwd)
    kept = [entry for entry in kept if not _has_once(entry)]
    result = grant_values(kept, request.values)
    held = approval_state.session_grants(host, session).get(label, {}).get("values", {})
    merged = merge_grants(held, result.accepted)
    report = _report(label, kept, ignored, result.accepted, result.refused)
    approval_state.record_grant(host, session, label, {
        "plugin": owner, "skill": skill, "at": time.time(), "entries": [entry_to_json(e) for e in kept],
        "values": {name: list(values) for name, values in merged.items()}, "report": report})
    return Verdict(True, report)


def decide(name: str, host: str, event: Mapping, request: Invocation):
    """Decide a grant, plan or link call and finish approved plans on successful completion."""
    if request.verb == "plan" and not request.error:
        from approval_state_plans import decide_plan
        return decide_plan(name, host, event, request)
    if name != "PreToolUse":
        return None
    if request.error:
        return approval_state.pre_output("deny", request.error)
    if request.verb == "link":
        return approval_state.pre_output("allow", "Printing this session's link for a child process")
    verdict = decide_grant(host, event, request)
    return approval_state.pre_output("allow" if verdict.allow else "deny", verdict.reason)


def matching_skill(host: str, session, tool: str, tool_input, command: Optional[str], cwd: str, held=None, *,
                   plan_outcome=None) -> Optional[str]:
    """The `<plugin>:<skill>` whose kept entry the write (a Bash command) or MCP call matches, else None. A session with
    no grant costs no classification."""
    held = approval_state.held_grants(host, session) if held is None else held
    if not held:
        return None
    entries, grants = [], {}
    for label, record in held.items():
        if "#once#" in label:
            continue
        grants[label] = {name: tuple(values) for name, values in record["values"].items()}
        for raw in record["entries"]:
            try:
                entry = entry_from_json(label, raw)
                if plan_outcome is not None or not _has_once(entry):
                    entries.append(entry)
            except ValueError:
                continue
    if command is not None:
        found = match_command(command, entries, grants, cwd, plan_outcome=plan_outcome)
    else:
        found = match_mcp(tool, tool_input, entries, grants, cwd, plan_outcome=plan_outcome)
    return found.skill if found else None


def matching_once(host: str, event: Mapping, tool: str, tool_input, command: Optional[str], cwd: str,
                  outcome, held: Mapping, *, allow_new: bool) -> Optional[str]:
    """Consume a main session's matching one-operation entry under the approval state lock."""
    session, tool_id = event.get("session_id"), event.get("tool_use_id")
    if (approval_state.session_key(session) is None or approval_state.parent_session() or event.get("agent_id")
            or not isinstance(tool_id, str) or not tool_id or tool == "mcp__datagrip__execute_sql_query"):
        return None
    if not any("#once#" in key for key in held):
        return None
    if outcome.critical or outcome.kind not in ("write", "always"):
        return None
    stamp = approval_state._once_flight(tool_id, tool, tool_input)

    def consume(data):
        for record_key, record in data["grants"].items():
            if "#once#" not in record_key:
                continue
            values = record["values"]
            if stamp in values.get("__once_inflight", []):
                return f"{record['plugin']}:{record['skill']}"
            if not allow_new:
                continue
            target = values.get("once_key", [])
            if len(target) != 1:
                continue
            label = f"{record['plugin']}:{record['skill']}"
            for raw in record["entries"]:
                try:
                    entry = entry_from_json(label, raw)
                except ValueError:
                    continue
                if entry.destructive != (outcome.kind == "always"):
                    continue
                if entry.is_mcp and (not isinstance(tool_input, Mapping) or set(tool_input) != set(entry.arguments)):
                    continue
                slots = [(f"delete:{value}", [value]) for value in values.get("once_id", [])] if entry.destructive else [("add", [])]
                for slot, ids in slots:
                    if slot in values.get("__once_used", []):
                        continue
                    grants = {label: {"once_key": target, "once_id": ids}}
                    found = (match_command(command, [entry], grants, cwd) if command is not None
                             else match_mcp(tool, tool_input, [entry], grants, cwd))
                    if found is None:
                        continue
                    values.setdefault("__once_used", []).append(slot)
                    values.setdefault("__once_inflight", []).append(stamp)
                    return label
        return None
    return approval_state._mutate(host, session, consume)


def run_cli(verb: str, args: list, environ=None) -> int:
    """Validate a plan, print a recorded grant report, or print the child link. Only the hook changes state."""
    environ = os.environ if environ is None else environ
    try:
        request = _parse(verb, args)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    if verb == "plan":
        print(f"Requested {'approval of' if request.entries else 'the end of'} the plan for {request.skill}.")
        return 0
    link = parent_link(environ)
    if verb == "link":
        print(link) if link else print("No session id is available to link.", file=sys.stderr)
        return 0 if link else 1
    host, _, session = (link or "").partition(":")
    held = approval_state.session_grants(host, session) if session else {}
    plugin, skill = split_skill(request.skill)
    records = [record for record in held.values()
               if record["skill"] == skill and plugin in (None, record["plugin"])]
    if records:
        print(max(records, key=lambda record: record["at"])["report"])
        return 0
    print(f"No grant of {request.skill} was recorded: the guard did not run for this call, or it is off.",
          file=sys.stderr)
    return 1
