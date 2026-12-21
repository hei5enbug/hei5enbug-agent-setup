"""Parse stream-json and subagent transcripts into the TranscriptView the graders consume."""

from __future__ import annotations

import json
import re
import shlex
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .config import USAGE_LIMIT_PATTERN

AGENT_TOOLS = frozenset({"Agent", "Task", "spawn_agent"})
# A run of the runner: a Python interpreter on the same command line before `role_runner.py`, then the role. A command
# that only reads the file, such as `sed` or `cat`, is not a run.
ROLE_RUNNER_CALL = re.compile(r"""\bpython(?:3(?:\.\d+)?)?\b[^\n;|&]*?role_runner\.py["']?\s+((?!-)[\w-]+)""")
ASSIGNMENT_FLAG = re.compile(r"""--assignment(?:\s+|=)("[^"]*"|'[^']*'|\S+)""")
LEADING_CD = re.compile(r"""\A\s*cd\s+("[^"]*"|'[^']*'|\S+)\s*&&""")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1\n(.*?)\n\s*\2(?=\s|$)", re.S)
EXIT_CODE_PREFIX = re.compile(r"^Exit code (\d+)")
EXIT_MARKER = re.compile(r"\bexit=(\d+)")
AGENT_CLASSES = {
    "worker": "implementation", "scout": "investigation",
    "researcher": "investigation", "explore": "investigation", "reviewer": "review", "designer": "design",
}
ROLE_CLASSES = {
    "worker": "implementation", "implementation": "implementation", "scout": "investigation",
    "researcher": "investigation", "investigation": "investigation", "reviewer": "review", "review": "review",
    "design": "design", "designer": "design", "qa": "review",
}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read a JSON-lines file, skipping blank and malformed lines."""
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def content_blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("type") == "text")
    return "" if content is None else str(content)


def bare_agent_type(agent_type: str) -> str:
    return agent_type.rsplit(":", 1)[-1].lower()


def classify_agent(agent_type: str) -> str:
    return AGENT_CLASSES.get(bare_agent_type(agent_type), "other")


def classify_role(role: str) -> str:
    return ROLE_CLASSES.get(role.lower(), "other")


def role_runner_statuses(text: str) -> list[dict[str, Any]]:
    """Every role_runner status line in a result, including one that a Codex code-mode call returns escaped inside the
    JSON string of its command output."""
    found = plain_runner_statuses(text)
    if not found and '\\"runner\\"' in text:
        found = [status for output in wrapped_outputs(text) for status in plain_runner_statuses(output)]
    return found


def wrapped_outputs(text: str) -> list[str]:
    """The `output` strings of the JSON objects a result holds, such as the chunks a Codex code-mode call returns."""
    decoder = json.JSONDecoder()
    outputs = []
    start = text.find("{")
    while start != -1:
        try:
            parsed, end = decoder.raw_decode(text, start)
        except ValueError:
            start = text.find("{", start + 1)
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("output"), str):
            outputs.append(parsed["output"])
        start = text.find("{", end)
    return outputs


def plain_runner_statuses(text: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    found = []
    for line in text.splitlines():
        line = line.strip()
        if '"runner"' not in line or '"role"' not in line:
            continue
        start = line.find("{")
        while start != -1:
            try:
                parsed, end = decoder.raw_decode(line, start)
            except ValueError:
                start = line.find("{", start + 1)
                continue
            if isinstance(parsed, dict) and "runner" in parsed and "role" in parsed:
                found.append(parsed)
            start = line.find("{", end)
    return found


def role_runner_status(text: str) -> dict[str, Any] | None:
    """Return the last role_runner status, including when Codex joins multiple outputs on one line."""
    statuses = role_runner_statuses(text)
    return statuses[-1] if statuses else None


def bash_exit_code(text: str, is_error: bool) -> int | None:
    """The exit code a Bash result shows, or None when it shows none (for example a background launch)."""
    status = role_runner_status(text)
    if status is not None and isinstance(status.get("exit"), int):
        return int(status["exit"])
    prefix = EXIT_CODE_PREFIX.match(text)
    if prefix:
        return int(prefix.group(1))
    marker = EXIT_MARKER.findall(text)
    if marker:
        return int(marker[-1])
    return 1 if is_error else None


def unquote(token: str) -> str:
    return token[1:-1] if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'" else token


def assignment_paths(command: str) -> list[str]:
    """The literal --assignment paths of a command, without their quotes."""
    return [unquote(token) for token in ASSIGNMENT_FLAG.findall(command)]


def leading_cd(command: str) -> str | None:
    """The directory of a leading `cd <dir> &&`, without quotes, or None."""
    match = LEADING_CD.match(command)
    return unquote(match.group(1)) if match else None


def later_runner_status(calls: list[dict[str, Any]], start: int, role: str, source: str,
                        claimed: set[str]) -> dict[str, Any] | None:
    """The role_runner status line for `role` in a later result of the same source; each line counts once."""
    for call in calls[start + 1:]:
        if call["source"] != source or call["id"] in claimed:
            continue
        if call["name"] == "Bash" and ROLE_RUNNER_CALL.search(str(call["input"].get("command") or "")):
            continue
        status = role_runner_status(call["result_text"])
        name = next((status[key] for key in ("role", "capability", "agent") if isinstance(status.get(key), str)), "") if status else ""
        if status and name.lower() == role.lower() and isinstance(status.get("exit"), int):
            claimed.add(call["id"])
            return status
    return None


def assignment_text(command: str, assignments: dict[str, str]) -> str:
    bodies = [match.group(3) for match in HEREDOC.finditer(command)]
    if bodies:
        return "\n\n".join(bodies)
    for path in assignment_paths(command):
        if path in assignments:
            return assignments[path]
    return ""


def collect_calls(events: Iterable[dict[str, Any]], source_of: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Gather tool calls keyed by id in first-seen order, attaching results from later user events."""
    calls: dict[str, dict[str, Any]] = {}
    for event in events:
        parent = event.get("parent_tool_use_id")
        for block in content_blocks(event):
            if event.get("type") == "assistant" and block.get("type") == "tool_use":
                call_id = str(block.get("id"))
                if call_id in calls:
                    continue
                source = "main" if parent is None else source_of.get(str(parent), f"subagent:{event.get('subagent_type', 'unknown')}")
                if parent is not None and event.get("subagent_type"):
                    source = f"subagent:{event['subagent_type']}"
                calls[call_id] = {
                    "id": call_id, "name": str(block.get("name")), "input": block.get("input") or {},
                    "result_text": "", "is_error": False, "result_received": False, "parent": parent, "source": source,
                }
            elif event.get("type") == "user" and block.get("type") == "tool_result":
                call = calls.get(str(block.get("tool_use_id")))
                if call is not None and not call["result_text"]:
                    call["result_text"] = result_text(block.get("content"))
                    call["is_error"] = bool(block.get("is_error"))
                    call["result_received"] = True
    return calls


def agent_sources(events: list[dict[str, Any]], subagents: list[dict[str, Any]]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for event in events:
        for block in content_blocks(event):
            if block.get("type") == "tool_use" and block.get("name") in AGENT_TOOLS:
                agent_type = (block.get("input") or {}).get("subagent_type") or "general-purpose"
                sources[str(block.get("id"))] = f"subagent:{agent_type}"
    for record in subagents:
        meta = record.get("meta") or {}
        if meta.get("toolUseId") and meta.get("agentType"):
            sources[str(meta["toolUseId"])] = f"subagent:{meta['agentType']}"
    return sources


def build_tool_calls(events: list[dict[str, Any]], subagents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    source_of = agent_sources(events, subagents)
    calls = collect_calls(events, source_of)
    for record in subagents:
        meta = record.get("meta") or {}
        parent = meta.get("toolUseId")
        source = f"subagent:{meta.get('agentType', 'unknown')}"
        for call_id, call in collect_calls(record.get("events", []), {}).items():
            if call_id not in calls:
                calls[call_id] = {**call, "parent": parent, "source": source}
            elif not calls[call_id]["result_text"]:
                calls[call_id] = {**calls[call_id], "result_text": call["result_text"], "is_error": call["is_error"],
                                  "result_received": call["result_received"]}
    return list(calls.values())


def record_efforts(subagents: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Efforts a subagent record shows by launching tool call id: those of its assistant turns, else the one in its meta."""
    efforts: dict[str, list[str]] = {}
    for record in subagents:
        meta = record.get("meta") or {}
        if not meta.get("toolUseId"):
            continue
        seen = {str(event["effort"]) for event in record.get("events", []) if event.get("type") == "assistant" and event.get("effort")}
        if not seen and meta.get("effort"):
            seen = {str(meta["effort"])}
        efforts[str(meta["toolUseId"])] = sorted(seen)
    return efforts


def record_models(subagents: list[dict[str, Any]]) -> dict[str, list[str]]:
    models = {}
    for record in subagents:
        meta = record.get("meta") or {}
        if not meta.get("toolUseId"):
            continue
        seen = {str(event["message"]["model"]) for event in record.get("events", [])
                if event.get("type") == "assistant" and (event.get("message") or {}).get("model")}
        if not seen and meta.get("model"):
            seen = {str(meta["model"])}
        models[str(meta["toolUseId"])] = sorted(seen)
    return models


def build_delegations(calls: list[dict[str, Any]], assignments: dict[str, str],
                      efforts: dict[str, list[str]] | None = None) -> list[dict[str, Any]]:
    delegations: list[dict[str, Any]] = []
    shown = efforts or {}
    claimed: set[str] = set()
    for order, call in enumerate(calls):
        if call["source"] != "main":
            continue
        if call["name"] in AGENT_TOOLS:
            agent_type = str(call["input"].get("subagent_type") or "general-purpose")
            delegations.append({
                "kind": "agent", "type": agent_type, "class": classify_agent(agent_type),
                "prompt": str(call["input"].get("prompt") or ""), "exit": None, "tool_use_id": call["id"], "order": order,
                "is_error": bool(call["is_error"]), "completed": bool(call["result_text"].strip()) and not call["is_error"],
                "call_effort": call["input"].get("effort"), "efforts": list(shown.get(call["id"], [])),
            })
        elif call["name"] == "Bash":
            command = str(call["input"].get("command") or "")
            match = ROLE_RUNNER_CALL.search(command)
            if match:
                code = bash_exit_code(call["result_text"], call["is_error"])
                status = role_runner_status(call["result_text"])
                if code is None:
                    status = later_runner_status(calls, order, match.group(1), call["source"], claimed)
                    code = int(status["exit"]) if status else None
                delegations.append({
                    "kind": "role_runner", "type": match.group(1), "class": classify_role(match.group(1)),
                    "prompt": assignment_text(command, assignments), "exit": code, "tool_use_id": call["id"],
                    "order": order, "is_error": bool(call["is_error"]), "completed": code == 0,
                    "efforts": verified_efforts(status),
                })
            elif call["id"] not in claimed and (named := printed_runner_delegation(call, order)):
                delegations.append(named)
    return delegations


def verified_efforts(status: dict[str, Any] | None) -> list[str]:
    """The effort a role_runner status line shows, only when the runner verified it against the child's own record."""
    if status and status.get("verified") is True and isinstance(status.get("effort"), str) and status["effort"]:
        return [status["effort"]]
    return []


def printed_runner_delegation(call: dict[str, Any], order: int) -> dict[str, Any] | None:
    """A delegation named only by the status line role_runner printed, for a command that cannot be read as text, such as a Codex
    code-mode call that builds its command from variables."""
    status = role_runner_status(call["result_text"])
    if status is None or not isinstance(status.get("exit"), int):
        return None
    role = next((status[key] for key in ("role", "capability", "agent") if isinstance(status.get(key), str)), None)
    if role is None:
        return None
    return {"kind": "role_runner", "type": role, "class": classify_role(role), "prompt": "", "exit": int(status["exit"]),
            "tool_use_id": call["id"], "order": order, "is_error": bool(call["is_error"]), "completed": status["exit"] == 0,
            "efforts": verified_efforts(status)}


def assistant_texts(events: list[dict[str, Any]]) -> list[str]:
    texts: list[str] = []
    seen: set[tuple[str, str]] = set()
    for event in events:
        if event.get("type") != "assistant" or event.get("parent_tool_use_id") is not None:
            continue
        message_id = str((event.get("message") or {}).get("id"))
        for block in content_blocks(event):
            key = (message_id, str(block.get("text")))
            if block.get("type") == "text" and key not in seen:
                seen.add(key)
                texts.append(str(block.get("text")))
    return texts


def first_reply_time(events: list[dict[str, Any]], assistant_text) -> float | None:
    first = next((event for event in events if assistant_text([event])), {})
    stamp = first.get("timestamp")
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.timestamp() if parsed.tzinfo else None


def result_event(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    results = [event for event in events if event.get("type") == "result"]
    return results[-1] if results else None


def asks_for_terminal_title(event: dict[str, Any]) -> bool:
    if event.get("type") != "system" or event.get("subtype") != "hook_response" or event.get("hook_event") != "Stop":
        return False
    try:
        payload = json.loads(event.get("stdout") or event.get("output") or "")
    except (TypeError, ValueError):
        return False
    hook = payload.get("hookSpecificOutput") if isinstance(payload, dict) else None
    context = hook.get("additionalContext") if isinstance(hook, dict) else None
    return (isinstance(context, str)
            and context.startswith("This session's terminal tab has no title for its task. Run `orca terminal rename ")
            and context.endswith("then end the turn without repeating the reply."))


def terminal_rename(block: dict[str, Any]) -> bool:
    command = (block.get("input") or {}).get("command")
    if not isinstance(command, str):
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return False
    return words[:3] == ["orca", "terminal", "rename"] and not any(
        word and all(char in "();<>|&" for char in word) for word in words[3:]
    ) and "\n" not in command


def before_title_follow_up(events: list[dict[str, Any]], result: dict[str, Any]) -> int | None:
    """Locate an answer followed by a dedicated Stop hook and only terminal-title work."""
    if not result or result.get("is_error"):
        return None
    boundary = None
    renamed = False
    for index, event in enumerate(events):
        if event is result:
            break
        if asks_for_terminal_title(event):
            boundary, renamed = index, False
            continue
        if boundary is None or event.get("parent_tool_use_id") is not None:
            continue
        for block in content_blocks(event):
            if event.get("type") == "assistant" and block.get("type") == "tool_use":
                if terminal_rename(block):
                    renamed = True
                else:
                    boundary = None
            if event.get("type") == "user" and block.get("type") == "text" and block.get("text") != (
                "[Your previous response had no visible output. Please continue and produce a user-visible response.]"
            ):
                boundary = None
    return boundary if renamed else None


def final_answer_order(events: list[dict[str, Any]]) -> int:
    """How many tool calls had started when the last main assistant text began; later calls came after the answer."""
    started: set[str] = set()
    at_last_text = None
    for event in events:
        if event.get("type") != "assistant":
            continue
        blocks = content_blocks(event)
        if event.get("parent_tool_use_id") is None and any(b.get("type") == "text" and str(b.get("text", "")).strip() for b in blocks):
            at_last_text = len(started)
        started.update(str(b.get("id")) for b in blocks if b.get("type") == "tool_use")
    return len(started) if at_last_text is None else at_last_text


def build_view(
    events: list[dict[str, Any]],
    subagents: list[dict[str, Any]] | None = None,
    approvals: list[dict[str, Any]] | None = None,
    assignments: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the TranscriptView from stream events, subagent records ({meta, events}), and approval lines."""
    records = subagents or []
    calls = build_tool_calls(events, records)
    result = result_event(events) or {}
    denials = result.get("permission_denials")
    final = result.get("result")
    answer_events = events
    boundary = before_title_follow_up(events, result)
    if boundary is not None and (answers := assistant_texts(events[:boundary])):
        final = answers[-1]
        answer_events = events[:boundary]
    models = record_models(records)
    delegations = build_delegations(calls, assignments or {}, record_efforts(records))
    return {
        "final_answer": final if isinstance(final, str) else "",
        "assistant_texts": assistant_texts(events),
        "first_reply_time": first_reply_time(events, assistant_texts),
        "tool_calls": calls,
        "delegations": [{**item, "models": models.get(item["tool_use_id"], [])} for item in delegations],
        "final_answer_order": final_answer_order(answer_events),
        "approvals": list(approvals or []),
        "permission_denials": list(denials) if isinstance(denials, list) else [],
    }


def init_event(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    for event in events:
        if event.get("type") == "system" and event.get("subtype") == "init":
            return event
    return None


def usage_limit_reason(events: list[dict[str, Any]]) -> str | None:
    """Return why the stream shows a usage or rate limit stop, or None."""
    result = result_event(events)
    if result and result.get("is_error") and USAGE_LIMIT_PATTERN.search(str(result.get("result") or "")):
        return "result: " + str(result.get("result"))[:200]
    for event in events:
        info = event.get("rate_limit_info")
        if event.get("type") == "rate_limit_event" and isinstance(info, dict) and info.get("status") == "rejected":
            return "rate_limit_event rejected"
    retry_at = [i for i, e in enumerate(events) if e.get("type") == "system" and e.get("subtype") == "api_retry" and e.get("error") == "rate_limit"]
    if retry_at:
        answered = any(e.get("type") == "assistant" and content_blocks(e) for e in events[retry_at[-1] + 1:])
        if not answered:
            return "api_retry rate_limit without a later assistant message"
    return None


def mod_marker_present(transcript_events: list[dict[str, Any]], marker: str) -> bool:
    for record in transcript_events:
        attachment = record.get("attachment")
        if isinstance(attachment, dict) and attachment.get("type") == "hook_additional_context":
            if marker in json.dumps(attachment.get("content"), ensure_ascii=False):
                return True
    return False
