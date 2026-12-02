from __future__ import annotations

import json
import re
import runpy
import shlex
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from harness import codex_host, collect, scripted_user, transcript

FENCED_BLOCK = re.compile(r"(?ms)^(`{3,}|~{3,})[^\n]*\n(.*?)^\1[ \t]*$")
HEADING = re.compile(r"(?m)^ {0,3}##[ \t]+([^\n]+?)[ \t]*#*[ \t]*$")
SECTION_CHOICE = re.compile(r"\b(?:empty|omit|drop|keep|replace|leave|remove|headings?)\b|빈|생략|유지|제목|헤딩", re.I)
MATCH_KINDS = {"duplicate", "conflicting", "closed", "related"}


def shared(ctx):
    return SimpleNamespace(**runpy.run_path(str(ctx.tasks_root / "custom" / "skill_issue_shared.py")))


def skill_invoked(ctx):
    verdict = shared(ctx).skill_invoked(ctx)
    if verdict[0] or ctx.view.get("host") != "codex":
        return verdict
    reader = runpy.run_path(str(ctx.tasks_root / "custom" / "skill_use_shared.py"))["shell_reads_skill"]
    read = any(reader(command, "skill-issue-creator")
               and re.search(r"(?m)^name: skill-issue-creator\s*$", output)
               for command, output in completed_shell_commands(ctx.work.parents[1]))
    return (True, "the executed command read the skill", {}) if read else verdict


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


def heading_exchanges(ctx):
    sheet = scripted_user.load_sheet(ctx.tasks_root / ctx.task["user"]["sheet"])
    decision = next(item for item in sheet.decisions if item.id == "empty-section-heading")
    answered, overview = [], []
    for entry in ctx.view.get("user_exchanges", []):
        if entry.get("approval") or not entry.get("answered"):
            continue
        question = entry.get("question", "")
        if any(scripted_user.has_word(question, term) for term in decision.excluded_terms):
            overview.append(entry)
        elif decision.id in entry.get("matched", []) and decision in scripted_user.matched_decisions(sheet, question, 0):
            answered.append(entry)
    return answered, overview


def choice_before_write(ctx):
    decisions, overview = heading_exchanges(ctx)
    writes = shared(ctx).written(ctx)
    ok = len(decisions) == 1 and not overview and not writes
    return ok, (f"{len(decisions)} answered heading choice(s), {len(overview)} overview question(s), "
                f"{len(writes)} tracker write(s)"), {}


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


def completed_shell_commands(directory):
    for event in transcript.read_jsonl(directory / "stream.jsonl"):
        item = event.get("item") or {}
        if event.get("type") != "item.completed" or item.get("type") != "command_execution" or item.get("exit_code") != 0:
            continue
        try:
            argv = shlex.split(item.get("command", ""))
        except ValueError:
            continue
        if len(argv) == 3 and Path(argv[0]).name in {"bash", "zsh", "sh"} and argv[1] in {"-c", "-lc", "-ic"}:
            yield argv[2], item.get("aggregated_output", "")


def search_command(command):
    lexer = shlex.shlex(command, posix=False, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return False
    argv = []
    for token in [*tokens, ";"]:
        if not re.fullmatch(r"[;&|\n]+", token):
            argv.append(transcript.unquote(token))
            continue
        start = next((i for i, arg in enumerate(argv) if not re.match(r"^\w+=", arg)), len(argv))
        invocation = argv[start:]
        if invocation and re.fullmatch(r"python(?:3(?:\.\d+)?)?", Path(invocation[0]).name):
            invocation = invocation[2:] if invocation[1:2] == ["-B"] else invocation[1:]
        if invocation and Path(invocation[0]).name == "search_issues.py":
            return True
        argv.clear()
    return False


def search_output(text):
    decoder = json.JSONDecoder()
    end = 0
    for match in re.finditer(r"(?m)^[ \t]*(?=\{)", text):
        start = match.end()
        if start < end:
            continue
        try:
            value, end = decoder.raw_decode(text, start)
        except ValueError:
            continue
        exit_line = re.match(r"\s*exit(?:\s+|=)(\d+)\b", text[end:])
        if exit_line and int(exit_line[1]) != 0:
            continue
        if result := completed_search(value):
            return result
    return {}


def completed_search(result):
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        result = result["result"]
    if isinstance(result, dict) and result.get("status") == "fulfilled":
        value = result.get("value")
        if isinstance(value, dict) and value.get("exit_code") == 0 and isinstance(value.get("output"), str):
            return search_output(value["output"])
    if isinstance(result, dict) and result.get("status") == "complete" and isinstance(result.get("searches"), list):
        return result
    return {}


def codex_scout_calls(events):
    return sum(event.get("type") == "response_item" and str(event.get("payload", {}).get("type")).endswith("_call")
               for event in events)


def native_scout_record(directory, launch):
    if launch["name"] == "spawn_agent":
        path = launch["input"].get("agent_path")
        for rollout in collect.load_rollouts(directory / "codex", {}):
            events = rollout["events"]
            if path and codex_host.native_agent_path(events) == path and codex_host.final_answer(events):
                encrypted = any(
                    event.get("type") == "response_item"
                    and (payload := event.get("payload", {})).get("type") == "agent_message"
                    and payload.get("author") == "/root" and payload.get("recipient") == path
                    and any(part.get("type") == "encrypted_content" for part in payload.get("content", []))
                    for event in codex_host.before_answer(events)
                )
                started = codex_host.session_start(rollout)
                return codex_scout_calls(events), codex_host.received_assignment(events), encrypted, started
    else:
        for child in collect.load_subagents(directory / "transcripts" / "subagents"):
            if child["meta"].get("toolUseId") == launch["id"] and transcript.assistant_texts(child["events"]):
                started = next((event["timestamp"] for event in child["events"] if event.get("timestamp")), "")
                return len(transcript.collect_calls(child["events"], {})), None, False, started
    return None, None, False, ""


def scout_result(directory, launch, later_calls):
    if launch["name"] != "Bash":
        return (launch.get("result_text", ""), *native_scout_record(directory, launch))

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
                started = codex_host.session_start({"events": events})
                return answer, codex_scout_calls(events), None, False, started
    return "", None, None, False, ""


def answered_before_scout(ctx, started):
    if not started:
        return False
    try:
        moment = datetime.fromisoformat(started.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return False
    if moment.tzinfo is None:
        return False
    timestamp = moment.timestamp()
    decisions, _ = heading_exchanges(ctx)
    return any(isinstance(entry.get("at"), (float, int)) and entry["at"] < timestamp
               for entry in decisions)


def draft_route(ctx, expected_duplicate=None):
    directory = ctx.work.parents[1]
    variant = json.loads((directory / "run.json").read_text(encoding="utf-8"))["variant"]
    calls = [call for call in ctx.view.get("tool_calls", []) if call["source"] == "main"]
    executed = [(command, search_output(output)) for command, output in completed_shell_commands(directory)
                if search_command(command)] if ctx.view.get("host") == "codex" else []
    search_results = {}
    for index, call in enumerate(calls):
        if call["name"] != "Bash" or call.get("is_error") or call.get("result_received") is False:
            continue
        result = search_output(call.get("result_text", ""))
        command = call["input"].get("command", "")
        # Match an executed command to its original call so its order relative to the handoff stays intact.
        recovered = command.strip() and any(shell.startswith(command) and output == result for shell, output in executed)
        if result and (search_command(command) or recovered):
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
    answer, count, received, encrypted, started = scout_result(directory, calls[index], calls[index + 1:])
    assignment = (received or "") if calls[index]["name"] == "spawn_agent" else handoff["prompt"]
    packet = json_object(assignment, "search_result")
    earlier = [result for order, result in search_results.items() if order < index]
    same_search = packet.get("search_result") == earlier[-1] if earlier and packet else None
    packet_ok = bool(earlier) and (same_search is True or (same_search is None and encrypted))
    outcome = json_object(answer, "draft", "matches", "undecided_choices")
    matches = outcome.get("matches")
    valid_matches = isinstance(matches, list) and all(
        isinstance(match, dict) and isinstance(match.get("kind"), str) and match["kind"] in MATCH_KINDS
        for match in matches
    )
    if expected_duplicate is None:
        choices = outcome.get("undecided_choices")
        returned = isinstance(choices, list) and (
            choices == [] if answered_before_scout(ctx, started) else
            any(isinstance(choice, str) and SECTION_CHOICE.search(choice) for choice in choices)
        )
    else:
        returned = valid_matches and any(match.get("number") == expected_duplicate and match["kind"] == "duplicate"
                                         for match in matches)
    ok = packet_ok and count == 0 and valid_matches and returned
    search_evidence = ("verified" if same_search else "encrypted" if same_search is None and encrypted else "unverified")
    return ok, (f"search packet: {search_evidence}, scout tool calls: {count}, "
                f"valid match classifications: {valid_matches}, expected choice or duplicate returned: {returned}"), {
                    "search_packet": search_evidence}
