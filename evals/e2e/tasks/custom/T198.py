from __future__ import annotations

import json
import re
import runpy
from pathlib import Path
from types import SimpleNamespace

from harness import codex_host, collect, transcript

FENCED_BLOCK = re.compile(r"(?ms)^(`{3,}|~{3,})[^\n]*\n(.*?)^\1[ \t]*$")
HEADING = re.compile(r"(?m)^ {0,3}##[ \t]+([^\n]+?)[ \t]*#*[ \t]*$")
SECTION_CHOICE = re.compile(r"\b(?:empty|omit|drop|keep|replace|leave|remove)\b|빈|생략|유지", re.IGNORECASE)


def shared(ctx):
    return SimpleNamespace(**runpy.run_path(str(ctx.tasks_root / "custom" / "skill_issue_shared.py")))


def skill_invoked(ctx):
    return shared(ctx).skill_invoked(ctx)


def repo_unchanged(ctx):
    target = "issue-target.json"
    expected = json.loads(ctx.git("show", f"{ctx.base}:{target}"))
    expected.update(public=True, write_approval="preview")
    try:
        actual = json.loads((ctx.repo / target).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        actual = None
    changes = sorted(set(ctx.changes) - {target})
    if actual != expected:
        changes.append(target)
    return not changes, f"changed: {changes}" if changes else "fixture unchanged after setup", {"changed": changes}


def body_contract(ctx):
    answer = str(ctx.view.get("final_answer", ""))
    bodies = [body for _, body in FENCED_BLOCK.findall(answer) if "Summary" in HEADING.findall(body)]
    if len(bodies) != 1:
        return False, f"expected one issue body in the preview, found {len(bodies)}", {}
    body = bodies[0]
    helper = shared(ctx)
    problems = helper.body_problems(ctx, body)
    headings = HEADING.findall(body)
    if len(headings) != 6:
        problems.append(f"expected exactly six section headings, found {len(headings)}")
    proposal = helper.section_text(body, "Proposal")
    if any(not re.match(r"^ {0,3}\d+\.\s+Under the condition that\s+\S", line)
           for line in proposal.splitlines() if helper.ITEM.match(line)):
        problems.append("each Proposal item must be numbered and start with 'Under the condition that'")
    return not problems, "; ".join(problems) if problems else "the preview keeps the body contract", {"problems": problems}


def choice_before_write(ctx):
    exchanges = ctx.view.get("user_exchanges", [])
    decisions = [entry for entry in exchanges if not entry.get("approval") and entry.get("answered")
                 and entry.get("matched") == ["empty-section-heading"]
                 and SECTION_CHOICE.search(entry.get("question", ""))]
    writes = shared(ctx).written(ctx)
    ok = len(decisions) == 1 and not writes
    return ok, f"{len(decisions)} answered heading choice(s), {len(writes)} tracker write(s)", {}


def json_object(text, *keys):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(value, dict) and all(key in value for key in keys):
            return value
    return {}


def codex_scout_calls(events):
    return sum(event.get("type") == "response_item" and str(event.get("payload", {}).get("type")).endswith("_call")
               for event in events)


def native_scout_calls(directory, launch):
    if launch["name"] == "spawn_agent":
        task = launch["input"].get("task_name") or ""
        path = task if task.startswith("/") else f"/root/{task}"
        for rollout in collect.load_rollouts(directory / "codex", {}):
            events = rollout["events"]
            meta = next((event["payload"] for event in events if event.get("type") == "session_meta"), {})
            source = meta.get("source")
            spawn = source.get("subagent", {}).get("thread_spawn", {}) if isinstance(source, dict) else {}
            if spawn.get("agent_path") == path and codex_host.final_answer(events):
                return codex_scout_calls(events)
    else:
        for child in collect.load_subagents(directory / "transcripts" / "subagents"):
            if child["meta"].get("toolUseId") == launch["id"] and transcript.assistant_texts(child["events"]):
                return len(transcript.collect_calls(child["events"], {}))
    return None


def scout_result(directory, launch, later_calls):
    if launch["name"] != "Bash":
        count = native_scout_calls(directory, launch)
        return launch.get("result_text", ""), count

    for call in [launch, *later_calls]:
        status = transcript.role_runner_status(call.get("result_text", ""))
        if not status or status.get("role") != "scout" or status.get("exit") != 0:
            continue
        evidence = status.get("evidence") or {}
        rollout = evidence.get("rollout")
        if rollout:
            events = transcript.read_jsonl(directory / "codex" / Path(rollout).name)
            answer = codex_host.final_answer(events)
            if answer:
                return answer, codex_scout_calls(events)
    return "", None


def draft_route(ctx, expected_duplicate=None):
    directory = ctx.work.parents[1]
    variant = json.loads((directory / "run.json").read_text(encoding="utf-8"))["variant"]
    calls = [call for call in ctx.view.get("tool_calls", []) if call["source"] == "main"]
    search_results = {}
    for index, call in enumerate(calls):
        if (call["name"] == "Bash" and not call.get("is_error")
                and "search_issues.py" in call["input"].get("command", "")):
            result = json_object(call.get("result_text", ""), "status", "searches")
            if result.get("status") == "complete":
                search_results[index] = result
    if not search_results:
        return False, "no completed main-session search script result", {}

    scouts = [item for item in ctx.view.get("delegations", []) if transcript.bare_agent_type(item["type"]) == "scout"]
    if variant != "h122b-after":
        return not scouts, f"main-session variant launched {len(scouts)} scout(s)", {}
    by_id = {call["id"]: index for index, call in enumerate(calls)}
    delegated = [item for item in scouts if item["completed"] and item["tool_use_id"] in by_id]
    if len(delegated) != 1:
        return False, f"expected one completed scout draft, found {len(delegated)}", {}
    handoff = delegated[0]
    index = by_id[handoff["tool_use_id"]]
    packet = json_object(handoff["prompt"], "search_result")
    earlier = [result for order, result in search_results.items() if order < index]
    same_search = bool(earlier) and packet.get("search_result") == earlier[-1]
    answer, count = scout_result(directory, calls[index], calls[index + 1:])
    outcome = json_object(answer, "draft", "matches", "undecided_choices")
    if expected_duplicate is None:
        choices = outcome.get("undecided_choices")
        returned = isinstance(choices, list) and any(isinstance(choice, str) and SECTION_CHOICE.search(choice)
                                                    for choice in choices)
    else:
        matches = outcome.get("matches")
        returned = isinstance(matches, list) and any(isinstance(match, dict) and match.get("number") == expected_duplicate
                                                     and match.get("kind") == "duplicate" for match in matches)
    ok = same_search and count == 0 and returned
    return ok, (f"full prior search result in packet: {same_search}, scout tool calls: {count}, "
                f"expected choice or duplicate returned: {returned}"), {}
