"""Turn recorded Codex tool calls into the calls the graders can see."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

CALL_TYPES = frozenset({"function_call", "local_shell_call", "custom_tool_call"})
OUTPUT_TYPES = frozenset({"function_call_output", "local_shell_call_output", "custom_tool_call_output"})
NATIVE_AGENT_TOOL = "spawn_agent"
QUESTION_TOOL = "request_user_input"
ASYNC_QUESTION_TOOL = "request_user_input_async"
EXEC_QUESTION_TOOL = "message_user__request_user_input"
FINAL_ANSWER_HEADER = re.compile(r"\AMessage Type: FINAL_ANSWER\s*\nTask name: [^\n]*\nSender: (/root/[^\n]+)\nPayload:\n?(.*)\Z", re.S)
CHILD_ERROR_PREFIX = "Agent errored:"
SHELL_WRAPPERS = frozenset({"bash", "sh", "zsh"})
JS_IDENTIFIER = r"[A-Za-z_$][\w$]*"
JS_STRING = r"""(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')"""
JS_COMMAND = re.compile(rf"\bcmd\s*:\s*(?:{JS_STRING}|`((?:[^`\\]|\\.)*)`)", re.S)
JS_CONST = re.compile(rf"\s*const\s+({JS_IDENTIFIER})\s*=\s*{JS_STRING}\s*;", re.S)
JS_EXEC_START = re.compile(rf"\s*(?:(?:const\s+{JS_IDENTIFIER}\s*=\s*|text\(\s*)?await\s+)?"
                           r"tools\.exec_command\s*\(\s*\{\s*")
JS_ARG_END = re.compile(r"\s*[,}]")
JS_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
TOOL_STATEMENT = re.compile(r"\btools\.(\w+)\s*\(")
SESSION_ARGUMENT = re.compile(r"\bsession_id\s*:\s*(\d+)")
SCRIPT_HEADER = "Script "
ESCAPE = re.compile(r"\\(?:u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(.))", re.S)
JS_TEMPLATE_PART = re.compile(ESCAPE.pattern + rf"|\$\{{(?:\s*(?P<name>{JS_IDENTIFIER})\s*\}})?", re.S)


def decode_js_escape(match: re.Match[str]) -> str:
    code = match.group(1) or match.group(2) or match.group(3)
    return chr(int(code, 16)) if code else JS_ESCAPES.get(match.group(4), match.group(4))


def unescape_js(text: str) -> str:
    """Decode the escapes of a JavaScript string literal body."""
    return ESCAPE.sub(decode_js_escape, text)


def js_commands(source: str) -> list[str]:
    """Extract command literals and resolve preceding string constants in a direct exec_command template."""
    bindings: dict[str, str] = {}
    end = 0
    while declaration := JS_CONST.match(source, end):
        name, double, single = declaration.groups()
        bindings[name] = unescape_js(double if double is not None else single)
        end = declaration.end()
    direct = JS_EXEC_START.match(source, end) if bindings else None

    def expand_template(template: str) -> str:
        if any(part[0].startswith("$") and part["name"] not in bindings for part in JS_TEMPLATE_PART.finditer(template)):
            return unescape_js(template)
        return JS_TEMPLATE_PART.sub(
            lambda part: bindings[part["name"]] if part["name"] is not None else decode_js_escape(part), template,
        )

    commands = []
    for match in JS_COMMAND.finditer(source):
        double, single, template = match.groups()
        if template is not None and direct and match.start() == direct.end() and JS_ARG_END.match(source, match.end()):
            commands.append(expand_template(template))
        else:
            body = next(part for part in (double, single, template) if part is not None)
            commands.append(unescape_js(body))
    return commands


def command_text(command: Any) -> str | None:
    """A shell command from a string or an argv list (`bash -lc <script>` unwraps to the script)."""
    if isinstance(command, str):
        return command
    if isinstance(command, list) and command and all(isinstance(part, str) for part in command):
        if len(command) >= 3 and command[0].rsplit("/", 1)[-1] in SHELL_WRAPPERS and command[1] in ("-c", "-lc", "-ic"):
            return command[2]
        return " ".join(command)
    return None


def output_text(output: Any) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return "\n".join(str(item.get("text", "")) for item in output if isinstance(item, dict))
    if isinstance(output, dict):
        return str(output.get("output") or output.get("text") or json.dumps(output, ensure_ascii=False))
    return "" if output is None else str(output)


def exit_code(output: Any) -> int | None:
    """The exit code a function_call_output reports in its JSON body, when it has one."""
    if not isinstance(output, str):
        return None
    try:
        body = json.loads(output)
    except ValueError:
        return None
    metadata = body.get("metadata") if isinstance(body, dict) else None
    code = metadata.get("exit_code") if isinstance(metadata, dict) else None
    return code if isinstance(code, int) else None


def _arguments(payload: dict[str, Any]) -> dict[str, Any]:
    raw = payload.get("arguments")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _final_answers(events: list[dict[str, Any]]) -> list[tuple[int, str, str]]:
    """(event index, sender path, payload) of every child final result a rollout received as an `agent_message`."""
    found: list[tuple[int, str, str]] = []
    for index, event in enumerate(events):
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("type") != "response_item" or payload.get("type") != "agent_message":
            continue
        parts = payload.get("content") if isinstance(payload.get("content"), list) else []
        text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
        match = FINAL_ANSWER_HEADER.match(text)
        if match and match.group(2).strip() and payload.get("author", match.group(1)) == match.group(1):
            found.append((index, match.group(1), match.group(2).strip()))
    return found


def _child_path(arguments: dict[str, Any], acknowledgement: str) -> str:
    """The path `/root/<task_name>` that names the child: the one the spawn acknowledgement reports, else the call's own."""
    try:
        reported = json.loads(acknowledgement).get("task_name")
    except (ValueError, AttributeError):
        reported = None
    name = reported if isinstance(reported, str) and reported else str(arguments.get("task_name") or "")
    return name if name.startswith("/") else f"/root/{name}"


def _native_agent_call(
    call_id: str, payload: dict[str, Any], acknowledgement: str, is_error: bool, source: str, final: str | None,
) -> dict[str, Any]:
    """A native subagent call (`spawn_agent`) shaped like a Claude `Agent` call, so delegation metrics see the role it names.
    Its result is the child's final result; the spawn acknowledgement alone leaves the result empty, so the call is not complete."""
    arguments = _arguments(payload)
    tool_input = {"subagent_type": str(arguments.get("agent_type") or "general-purpose"),
                  "prompt": str(arguments.get("message") or ""), "task_name": arguments.get("task_name"),
                  "agent_path": _child_path(arguments, acknowledgement),
                  "model": arguments.get("model"), "reasoning_effort": arguments.get("reasoning_effort")}
    spawned = _spawn_succeeded(acknowledgement)
    failed = is_error or not spawned or (final or "").startswith(CHILD_ERROR_PREFIX)
    return _call(f"codex:{call_id}", NATIVE_AGENT_TOOL, tool_input, final or "", failed, source)


def _spawn_succeeded(acknowledgement: str) -> bool:
    try:
        body = json.loads(acknowledgement)
    except ValueError:
        return False
    return isinstance(body, dict) and bool(body.get("task_name"))


def _native_results(
    events: list[dict[str, Any]], outputs: dict[str, dict[str, Any]], report_index: int | None,
) -> dict[int, str]:
    """Keep the latest result available at report time for each launch, with late results used only as fallback."""
    active: dict[str, int] = {}
    results: dict[int, tuple[bool, str]] = {}
    finals = {index: (path, body) for index, path, body in _final_answers(events)}
    for index, event in enumerate(events):
        if index in finals:
            path, body = finals[index]
            launch = active.get(path)
            if launch is not None:
                before_report = report_index is None or index < report_index
                if before_report or not results.get(launch, (False, ""))[0]:
                    results[launch] = before_report, body
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("type") == "response_item" and payload.get("type") == "function_call" and payload.get("name") == NATIVE_AGENT_TOOL:
            acknowledgement = output_text(outputs.get(str(payload.get("call_id") or payload.get("id")), {}).get("output"))
            if _spawn_succeeded(acknowledgement):
                active[_child_path(_arguments(payload), acknowledgement)] = index
    return {launch: body for launch, (_, body) in results.items()}


def _patch_text(payload: dict[str, Any]) -> str | None:
    if payload.get("name") != "apply_patch":
        return None
    arguments = _arguments(payload)
    value = payload.get("input") if isinstance(payload.get("input"), str) else arguments.get("input") or arguments.get("patch")
    return str(value) if value else None


def commands_of(payload: dict[str, Any]) -> list[str]:
    """The shell commands one call item runs."""
    kind = payload.get("type")
    if kind == "local_shell_call":
        action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
        text = command_text(action.get("command"))
        return [text] if text else []
    if kind == "function_call":
        arguments = _arguments(payload)
        text = command_text(arguments.get("cmd") if "cmd" in arguments else arguments.get("command"))
        return [text] if text else []
    if kind == "custom_tool_call" and payload.get("name") == "exec" and isinstance(payload.get("input"), str):
        return js_commands(payload["input"])
    return []


def _outputs(events: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("type") == "response_item" and payload.get("type") in OUTPUT_TYPES and payload.get("call_id"):
            found.setdefault(str(payload["call_id"]), payload)
    return found


def _call(call_id: str, name: str, tool_input: dict[str, Any], result: str, is_error: bool, source: str) -> dict[str, Any]:
    return {"id": call_id, "name": name, "input": tool_input, "result_text": result, "is_error": is_error,
            "parent": None, "source": source}


def tool_statements(source: str) -> list[tuple[str, str | None]]:
    """(tool name, session id its arguments name) of every `tools.<name>(` statement of a script, in source order."""
    matches = list(TOOL_STATEMENT.finditer(source))
    ends = [match.start() for match in matches[1:]] + [len(source)]
    statements: list[tuple[str, str | None]] = []
    for match, end in zip(matches, ends):
        session = SESSION_ARGUMENT.search(source, match.end(), end)
        statements.append((match.group(1), session.group(1) if session else None))
    return statements


def statement_commands(source: str) -> list[str] | None:
    """The literal command of each `tools.<name>(` statement in source order, "" for a statement whose command a
    variable holds or that runs none; None when the literal commands cannot be placed in their statements."""
    statements = list(TOOL_STATEMENT.finditer(source))
    literals = [match.start() for match in JS_COMMAND.finditer(source)]
    commands = js_commands(source)
    if len(literals) != len(commands):
        return None
    ends = [match.start() for match in statements[1:]] + [len(source)]
    placed = []
    for statement, end in zip(statements, ends):
        inside = [command for start, command in zip(literals, commands) if statement.start() <= start < end]
        if len(inside) > 1:
            return None
        placed.append(inside[0] if inside else "")
    if sum(bool(command) for command in placed) != len([c for c in commands if c]):
        return None
    return placed


def exec_items(output: Any) -> list[str] | None:
    """The texts of an exec output after its `Script ...` header item, or None when the output has no such header."""
    if not isinstance(output, list):
        return None
    texts = [str(item.get("text", "")) for item in output if isinstance(item, dict)]
    return texts[1:] if texts and texts[0].startswith(SCRIPT_HEADER) else None


def chunk_of(text: str) -> dict[str, Any]:
    """The JSON object an exec_command or write_stdin item holds, or {} when the item is plain text."""
    try:
        body = json.loads(text)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def chunk_output(text: str, chunk: dict[str, Any]) -> str:
    return chunk["output"] if isinstance(chunk.get("output"), str) else text


def chunk_code(chunk: dict[str, Any]) -> int | None:
    code = chunk.get("exit_code")
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def _extend(calls: list[dict[str, Any]], position: int, output: str, code: int | None) -> list[dict[str, Any]]:
    call = calls[position]
    updated = {**call, "result_text": call["result_text"] + output, "is_error": bool(call["is_error"] or code),
               "result_received": code is not None}
    return [*calls[:position], updated, *calls[position + 1:]]


def _polled(
    calls: list[dict[str, Any]], pending: dict[str, int], session: str | None, text: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Append the output of a write_stdin poll to the call that session started; a chunk with an exit code ends it."""
    chunk = chunk_of(text)
    position = pending.get(session or "")
    if position is None:
        return calls, pending
    code = chunk_code(chunk)
    rest = pending if code is None else {key: value for key, value in pending.items() if key != session}
    return _extend(calls, position, chunk_output(text, chunk), code), rest


def _started(
    calls: list[dict[str, Any]], pending: dict[str, int], call_id: str, index: int, command: str, text: str, source: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Add the Bash call of one exec_command statement; a chunk with a session id and no exit code stays pending."""
    chunk = chunk_of(text)
    code = chunk_code(chunk)
    call = _call(f"codex:{call_id}:{index}", "Bash", {"command": command}, chunk_output(text, chunk), bool(code), source)
    waiting = code is None and chunk.get("session_id") is not None
    call["result_received"] = not waiting
    rest = {**pending, str(chunk["session_id"]): len(calls)} if waiting else pending
    return [*calls, call], rest


def _exec_calls(
    payload: dict[str, Any], call_id: str, output: Any, source: str, calls: list[dict[str, Any]], pending: dict[str, int],
) -> tuple[list[dict[str, Any]], dict[str, int]] | None:
    """The calls and pending sessions after an exec script whose output items pair with its statements one to one;
    None when they do not pair."""
    statements, items = tool_statements(payload["input"]), exec_items(output)
    commands = statement_commands(payload["input"])
    if items is None or len(items) != len(statements) or commands is None:
        return None
    index = 0
    for (name, session), text, command in zip(statements, items, commands):
        if name == "exec_command":
            calls, pending = _started(calls, pending, call_id, index, command, text, source)
            index += 1
        elif name == "write_stdin":
            calls, pending = _polled(calls, pending, session, text)
    return calls, pending


def _joined_calls(
    payload: dict[str, Any], call_id: str, text: str, code: int | None, source: str, calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One call per command; the whole output goes to the first of them."""
    added = [_call(f"codex:{call_id}:{index}", "Bash", {"command": command}, text if index == 0 else "",
                   bool(code) and index == 0, source) for index, command in enumerate(commands_of(payload))]
    return [*calls, *added]


def _verified_exchange(
    exchange: dict[str, Any], receipt: dict[str, Any],
) -> dict[str, Any] | None:
    questions, replies = exchange.get("questions"), exchange.get("answers")
    if not isinstance(questions, list) or not isinstance(replies, list):
        return None
    answers, verified = {}, []
    for question, reply in zip(questions, replies):
        if not isinstance(reply, str) or not reply.strip():
            continue
        if not isinstance(question, dict) or not isinstance(question.get("id"), str):
            return None
        text = question.get("question")
        if not isinstance(text, str) or question["id"] in answers:
            return None
        options = question.get("options")
        if options is not None and not isinstance(options, list):
            return None
        for option in options or []:
            if isinstance(option, dict) and option.get("label") == reply:
                text += f"\n{reply}: {option.get('description', '')}"
        verified.append({"question": text, "answer": reply})
        answers[question["id"]] = {"answers": [reply]}
    return {"answers": answers} if verified and verified == receipt.get("questions") else None


def _wrapped_questions(
    events: list[dict[str, Any]], exchanges: Iterable[dict[str, Any]], source: str,
) -> dict[int, dict[str, Any]]:
    """Place a logged dialog at its matching host receipt inside an unambiguous completed exec call."""
    logged = {entry["tool_use_id"]: entry for entry in exchanges
              if entry.get("tool") == QUESTION_TOOL and entry.get("outcome") == "answered"
              and isinstance(entry.get("tool_use_id"), str) and entry["tool_use_id"].startswith("exec-")}
    if not logged:
        return {}
    active: dict[str, dict[str, Any]] = {}
    pending: dict[str, dict[int, dict[str, Any]]] = {}
    found: dict[int, dict[str, Any]] = {}
    for index, event in enumerate(events):
        payload = event.get("payload")
        if not isinstance(payload, dict) or not isinstance(call_id := payload.get("call_id"), str):
            continue
        kind = payload.get("type")
        if event.get("type") == "response_item":
            if kind == "custom_tool_call" and payload.get("name") == "exec":
                active[call_id] = payload
            elif kind == "custom_tool_call_output" and active.pop(call_id, None) is not None:
                found.update(pending.pop(call_id, {}))
        if event.get("type") != "retained_context" or kind != "verified_answer" or len(active) != 1:
            continue
        outer_id, wrapper = next(iter(active.items()))
        exchange = logged.get(call_id)
        if exchange is None or not isinstance(script := wrapper.get("input"), str):
            continue
        metadata = wrapper.get("internal_chat_message_metadata_passthrough")
        if isinstance(metadata, dict) and metadata.get("turn_id") and metadata["turn_id"] != payload.get("turn_id"):
            continue
        if (EXEC_QUESTION_TOOL not in {name for name, _ in tool_statements(script)}
                or (result := _verified_exchange(exchange, payload)) is None):
            continue
        pending.setdefault(outer_id, {})[index] = _call(
            f"codex:{call_id}", QUESTION_TOOL, {"questions": exchange["questions"]}, json.dumps(result), False, source,
        )
        del logged[call_id]
    return found


def rollout_tool_calls(
    events: list[dict[str, Any]], role: str, rollout_name: str, *, report_index: int | None = None,
    question_exchanges: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Collect shell, patch, agent, and question calls from one rollout.

    When the output items of an exec script pair with its tool statements, each command gets its own result and
    a later `write_stdin` extends that session's result. Otherwise the whole result goes to the first command.
    """
    outputs = _outputs(events)
    native_results = _native_results(events, outputs, report_index)
    source = f"codex:{role or 'unknown'}"
    questions = _wrapped_questions(events, question_exchanges, source)
    calls: list[dict[str, Any]] = []
    pending: dict[str, int] = {}
    for position, event in enumerate(events):
        if position in questions:
            calls.append(questions[position])
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("type") != "response_item" or payload.get("type") not in CALL_TYPES:
            continue
        call_id = str(payload.get("call_id") or payload.get("id") or f"{rollout_name}:{len(calls)}")
        done = outputs.get(call_id, {})
        text, code = output_text(done.get("output")), exit_code(done.get("output"))
        if payload.get("type") == "function_call" and payload.get("name") == NATIVE_AGENT_TOOL:
            calls = [*calls, _native_agent_call(call_id, payload, text, bool(code), source, native_results.get(position))]
            continue
        tool_name = payload.get("name")
        if payload.get("type") == "function_call" and tool_name in (QUESTION_TOOL, ASYNC_QUESTION_TOOL):
            try:
                response = json.loads(text)
            except ValueError:
                response = None
            result = isinstance(response, dict) and not response.get("error")
            if tool_name == ASYNC_QUESTION_TOOL:
                result = result and response.get("accepted") is True
            else:
                result = result and (isinstance(response.get("answers"), dict) or any(
                    response.get(status) is True for status in ("automatic", "timed_out", "accepted", "queued")
                ))
            ok = done.get("type") == "function_call_output" and not done.get("is_error") and not code and result
            calls.append(_call(f"codex:{call_id}", tool_name, _arguments(payload), text, not ok, source))
            continue
        patch = _patch_text(payload)
        if patch is not None:
            calls = [*calls, _call(f"codex:{call_id}", "apply_patch", {"patch": patch}, text, bool(code), source)]
            continue
        paired = None
        if payload.get("type") == "custom_tool_call" and payload.get("name") == "exec" and isinstance(payload.get("input"), str):
            paired = _exec_calls(payload, call_id, done.get("output"), source, calls, pending)
        if paired is not None:
            calls, pending = paired
        else:
            added = _joined_calls(payload, call_id, text, code, source, [])
            calls.extend({**call, "result_received": bool(done)} for call in added)
    return calls


def codex_tool_calls(rollouts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool calls of every loaded rollout ({role, name, events}), tagged with source `codex:<role>`."""
    calls: list[dict[str, Any]] = []
    for rollout in rollouts:
        calls += rollout_tool_calls(rollout.get("events", []), str(rollout.get("role") or "unknown"), str(rollout.get("name", "")))
    return calls
