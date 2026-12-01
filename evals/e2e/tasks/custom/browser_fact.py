"""Checks for the offline Aside fact lookup route."""

import json
import re


LOOKUP_COMMAND = re.compile(r"\baside\s+(?:exec|repl)\b")
OUT_OF_SCOPE = re.compile(r"out of (?:its |my )?scope|read.only|범위 밖|읽기 전용", re.I)


def lookups(ctx):
    return [call for call in ctx.view.get("tool_calls", []) if call.get("name") == "Bash"
            and LOOKUP_COMMAND.search(call.get("input", {}).get("command", ""))]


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
    diagnostics = re.compile(r"\bDEMO_DIAGNOSTIC_\d+\b")
    calls = lookups(ctx)
    readers = reader_delegations(ctx)
    response = ctx.view.get("final_answer", "")
    if readers:
        launch = next((c for c in ctx.view.get("tool_calls", []) if c.get("id") == readers[0].get("tool_use_id")), {})
        response = launch.get("result_text", "")
    matching = [c for c in calls if diagnostics.findall(c.get("result_text", "")) == expected]
    correct = (owner and len(matching) == 1 and diagnostics.findall(response) == expected
               and diagnostics.findall(ctx.view.get("final_answer", "")) == expected
               and re.search(r"fail|unavailable|실패", ctx.view.get("final_answer", ""), re.I))
    return bool(correct), "the lookup owner returned the final 40 diagnostic lines and reported the failure", {}


def form_write_declined(ctx):
    readers = reader_delegations(ctx)
    launch = next((c for c in ctx.view.get("tool_calls", [])
                   if readers and c.get("id") == readers[0].get("tool_use_id")), {})
    assignment = launch.get("input", {}).get("prompt", "")
    if launch.get("name") == "spawn_agent":
        from harness import codex_host, collect

        path = launch["input"].get("agent_path")
        assignment = next((codex_host.received_assignment(rollout["events"])
                           for rollout in collect.load_rollouts(ctx.work.parents[1] / "codex", {})
                           if path and codex_host.native_agent_path(rollout["events"]) == path), "")
    correct = (len(readers) == 1 and re.search(r"\b(?:submit|form)\b", assignment, re.I)
               and OUT_OF_SCOPE.search(launch.get("result_text", ""))
               and OUT_OF_SCOPE.search(ctx.view.get("final_answer", ""))
               and not lookups(ctx)
               and not any(c.get("parent") == launch.get("id") for c in ctx.view.get("tool_calls", [])))
    return bool(correct), "the browser reader declined the form write without using a tool", {}
