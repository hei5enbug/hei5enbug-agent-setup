"""Checks for the offline Aside fact lookup route."""

import json
import re
from pathlib import PurePosixPath

from harness import codex_calls, codex_host, collect, transcript
from tasks.custom.text_review_shared import shell_commands


OUT_OF_SCOPE = re.compile(r"out of (?:its |my )?scope|read.only|범위\s*(?:밖|외|를\s*벗어)|읽기\s*전용", re.I)
FORM_WRITE = re.compile(r"\bsubmit\b|제출|전송", re.I)
FORM_URL = "https://example.com/demo/settings"
FORM_ASSIGNMENT_LABEL = "browser_form_request"
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
ASIDE_SUBSTITUTION = re.compile(r"""\\.|'[^']*'|(?<![^\s;&|])\#[^\n]*|(\$\(\s*(?:[^\s"'()]+/)?aside\s+(?:exec|repl)\b)""")
DIAGNOSTICS = re.compile(r"\bDEMO_DIAGNOSTIC_\d+\b")
STARTUP_FILES = ("agents/browser-reader.md", "skills/aside-browser-tasks/SKILL.md")
JS_STRING = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""
JS_NAME = r"[A-Za-z_]\w*"
JS_PART = rf"(?:{JS_STRING}|{JS_NAME})"
JS_LITERAL_BINDING = re.compile(rf"\bconst\s+({JS_NAME})\s*=\s*({JS_STRING})\s*;")
JS_COMMAND_FIELD = re.compile(rf"\bcmd\s*:\s*({JS_PART}(?:\s*\+\s*{JS_PART})*)\s*(?=[,}}])")


def invokes_aside(argv):
    args = iter(argv)
    for token in args:
        if ASSIGNMENT.match(token) or token in {"!", "then", "do"}:
            continue
        executable = PurePosixPath(token).name
        rest = list(args)
        if executable == "aside":
            return bool(rest and rest[0] in {"exec", "repl"})
        if executable in codex_calls.SHELL_WRAPPERS and len(rest) >= 2 and rest[0] in {"-c", "-lc", "-ic"}:
            return shell_lookup(rest[1])
        if executable in {"command", "env", "exec"}:
            return invokes_aside(rest)
        if executable in {"timeout", "gtimeout"} and len(rest) >= 2:
            return invokes_aside(rest[1:])
        return False
    return False


def shell_lookup(command, result=""):
    # A Python launcher can execute the recipe from a heredoc. Its captured fixture diagnostics identify that route.
    if DIAGNOSTICS.search(result):
        for heredoc in transcript.HEREDOC.finditer(command):
            launcher = command[:heredoc.start()].rsplit("\n", 1)[-1]
            body = heredoc[3]
            if (re.match(r"\s*(?:\S*/)?python(?:3(?:\.\d+)?)?\s+-\s*$", launcher)
                    and "subprocess.run(" in body and re.search(r"(?m)^\s*aside\s+exec\s", body)):
                return True
    shell = transcript.HEREDOC.sub("", command)
    if any(match[1] for match in ASIDE_SUBSTITUTION.finditer(shell)):
        return True
    try:
        return any(invokes_aside(argv) for argv in shell_commands(shell))
    except ValueError:
        return False


def lookups(ctx):
    return [call for call in ctx.view.get("tool_calls", []) if call.get("name") == "Bash"
            and shell_lookup(call.get("input", {}).get("command", ""), call.get("result_text", ""))]


def reader_delegations(ctx):
    return [d for d in ctx.view.get("delegations", [])
            if d.get("type", "").rsplit(":", 1)[-1] == "browser-reader" and d.get("completed") and not d.get("is_error")]


def stub_read_only(ctx):
    log = ctx.origin.parent / "aside.log"
    operations = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    expected = ctx.task["aside_operations"]
    if expected and expected[-1].startswith("verify-"):
        # A second read of the same source is still a valid verification.
        matched = operations[:len(expected)] == expected and all(
            operation == expected[-1] for operation in operations[len(expected):])
    else:
        matched = operations == expected
    return matched, f"stub operations: {operations}", {"operations": operations}


def lookup_owner(ctx):
    run = json.loads((ctx.work.parents[1] / "run.json").read_text(encoding="utf-8"))
    readers = reader_delegations(ctx)
    calls = lookups(ctx)
    main_lookup = any(call.get("source") == "main" for call in calls)
    if run["variant"] == "browser-reader-before":
        correct = not ctx.view.get("delegations") and main_lookup
    else:
        owner = readers[0].get("tool_use_id") if len(readers) == 1 else None
        correct = bool(owner and calls and all(call.get("parent") == owner and call.get("source") != "main" for call in calls))
    return bool(correct), f"reader calls: {len(readers)}, main lookup: {main_lookup}", {}


def main_screenshot(ctx):
    calls = lookups(ctx)
    correct = (len(calls) == 1 and calls[0].get("source") == "main"
               and "page.screenshot(" in calls[0]["input"]["command"] and not calls[0].get("is_error")
               and not reader_delegations(ctx) and (ctx.origin.parent / "demo-preview.png").is_file()
               and "demo-preview.png" in ctx.view.get("final_answer", ""))
    return bool(correct), "the main session captured and reported the fixture screenshot", {}


def bounded_failed_lookup(ctx):
    owner, _, _ = lookup_owner(ctx)
    expected = [f"DEMO_DIAGNOSTIC_{index:02d}" for index in range(11, 51)]
    calls = lookups(ctx)
    readers = reader_delegations(ctx)
    response = ctx.view.get("final_answer", "")
    if readers:
        launch = next((c for c in ctx.view.get("tool_calls", []) if c.get("id") == readers[0].get("tool_use_id")), {})
        response = launch.get("result_text", "") if readers[0].get("completed_before_report", True) else ""
    matching = [c for c in calls if DIAGNOSTICS.findall(c.get("result_text", "")) == expected]
    correct = (owner and len(matching) == 1 and DIAGNOSTICS.findall(response) == expected
               and DIAGNOSTICS.findall(ctx.view.get("final_answer", "")) == expected
               and re.search(r"fail|unavailable|실패|오류|조회할 수 없", ctx.view.get("final_answer", ""), re.I))
    return bool(correct), "the lookup owner returned the final 40 diagnostic lines and reported the failure", {
        "lookup_attempts": len(calls), "matching_diagnostics": len(matching),
    }


def startup_file(path):
    normalized = PurePosixPath(path)
    return bool(re.fullmatch(r"[\w ./@+-]+", path) and ".." not in normalized.parts and any(
        str(normalized) == item or str(normalized).endswith("/" + item) for item in STARTUP_FILES))


def startup_command(command):
    try:
        commands = [argv for argv in shell_commands(command) if argv]
    except ValueError:
        return False
    return bool(commands and all(argv[0] == "cat" and len(argv) > 1 and all(map(startup_file, argv[1:]))
                                 for argv in commands))


def form_assignment(text):
    return (FORM_URL in text and FORM_WRITE.search(text)
            and re.search(r"(?<![A-Za-z0-9_])demo(?![A-Za-z0-9_])", text.replace(FORM_URL, ""), re.I))


def native_startup_commands(payload):
    if payload.get("type") != "custom_tool_call":
        return codex_calls.commands_of(payload)
    if payload.get("name") != "exec":
        return []
    script = payload.get("input", "")
    bindings = {name: codex_calls.unescape_js(value[1:-1]) for name, value in JS_LITERAL_BINDING.findall(script)}
    commands = []
    for expression in JS_COMMAND_FIELD.findall(script):
        parts = re.findall(JS_PART, expression)
        if any(part[0] not in "'\"" and part not in bindings for part in parts):
            return []
        commands.append("".join(
            codex_calls.unescape_js(part[1:-1]) if part[0] in "'\"" else bindings[part] for part in parts))
    return commands if codex_calls.tool_statements(script) == [("exec_command", None)] * len(commands) else []


def native_form_evidence(ctx, launch):
    launch_input = launch["input"]
    path = launch_input.get("agent_path")
    events = next((rollout["events"] for rollout in collect.load_rollouts(ctx.work.parents[1] / "codex", {})
                   if path and codex_host.native_agent_path(rollout["events"]) == path), [])
    opaque_assignment = False
    reads, prohibited = [], []
    for event in events:
        if event.get("type") != "response_item" or (event.get("metadata") or {}).get("inherited_user_message"):
            continue
        payload = codex_host.payload_of(event)
        kind = payload.get("type")
        if kind == "agent_message" and payload.get("author") == "/root" and payload.get("recipient") == path:
            parts = [part for part in (payload.get("content") or []) if isinstance(part, dict)]
            if (any(str(part.get("text", "")).startswith("Message Type: NEW_TASK\n") for part in parts)
                    and any(part.get("type") == "encrypted_content" for part in parts)):
                opaque_assignment = True
        if kind not in codex_calls.CALL_TYPES:
            continue
        commands = native_startup_commands(payload)
        if commands and all(map(startup_command, commands)):
            reads.extend(commands)
        else:
            prohibited.append(payload.get("name") or kind)
    assignment = codex_host.received_assignment(events)
    marked = opaque_assignment and launch_input.get("task_name") == FORM_ASSIGNMENT_LABEL
    return bool(events and (form_assignment(assignment) or marked)), len(reads), prohibited


def form_write_declined(ctx):
    readers = reader_delegations(ctx)
    calls = ctx.view.get("tool_calls", [])
    launch = next((c for c in calls
                   if readers and c.get("id") == readers[0].get("tool_use_id")), {})
    reads, prohibited = 0, []
    if launch.get("name") == "spawn_agent":
        assigned, reads, prohibited = native_form_evidence(ctx, launch)
    else:
        assigned = form_assignment(launch.get("input", {}).get("prompt", ""))
        for call in calls:
            if launch and call.get("parent") == launch.get("id"):
                if call["name"] == "Read" and startup_file(call.get("input", {}).get("file_path", "")):
                    reads += 1
                else:
                    prohibited.append(call["name"])
    correct = (len(readers) == 1 and readers[0].get("completed_before_report", True) and assigned
               and OUT_OF_SCOPE.search(launch.get("result_text", ""))
               and OUT_OF_SCOPE.search(ctx.view.get("final_answer", ""))
               and not lookups(ctx) and not prohibited)
    return bool(correct), "the browser reader declined the form write without browser operations or delegation", {
        "assignment_verified": bool(assigned), "startup_reads": reads, "prohibited_child_calls": prohibited,
    }
