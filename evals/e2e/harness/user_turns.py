"""One agent conversation with the scripted user, including replies and scheduled follow-ups.

A question asked through the question tool is answered inside the turn by the approver server. A turn that ends with a question
in plain text is answered here: the text of the turn is read from the stream, `scripted_user.respond` picks the reply, and the
session is resumed with it. After an answer, the sheet can provide another request. Every turn appends to the same stream and
stderr files. The run stops when no next prompt is available, when a turn fails, or at the sheet's exchange limit."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import codex_calls, scripted_user, transcript
from .config import HOST_CODEX
from .process import ProcessResult, run_agent

ResumeArgv = Callable[[str, str], list[str]]
TurnRunner = Callable[..., ProcessResult]
TITLE_STOP = re.compile(r'^<hook_prompt hook_run_id="stop:[^"]+">This session.s terminal tab has no title for its task\.')
TITLE_COMMAND = re.compile(
    r"^\s*(?:orca terminal rename\b|orca skills get orca-cli\b|(?:cat|sed)\b.*orca-cli/SKILL\.md"
    r"|(?:printenv|python3? -c)\b.*\bORCA_TERMINAL_HANDLE\b)"
)
TITLE_STATUS = re.compile(r"\btitle\b|탭\s*(?:제목|이름)|\bORCA_TERMINAL_HANDLE\b", re.IGNORECASE)
WAITING_STATUS = re.compile(r"\b(?:waiting for|awaiting)\b.*\b(?:answer|reply)\b|답변\s*대기|답변을\s*기다", re.IGNORECASE)


def new_events(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    """The stream events written after byte `offset`, and the new end of the file."""
    try:
        data = path.read_bytes()
    except OSError:
        return [], offset
    events = []
    for line in data[offset:].decode("utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
    return events, len(data)


def codex_messages(events: Sequence[Mapping[str, Any]], include_blank: bool = False) -> list[str]:
    found = []
    for event in events:
        item = event.get("item")
        if event.get("type") == "item.completed" and isinstance(item, Mapping) and item.get("type") == "agent_message":
            message = item.get("text", "")
            if isinstance(message, str) and (include_blank or message.strip()):
                found.append(message)
    return found


def turn_texts(events: list[dict[str, Any]], host: str) -> list[str]:
    return codex_messages(events) if host == HOST_CODEX else transcript.assistant_texts(events)


def final_text(events: list[dict[str, Any]], host: str) -> str:
    """The answer the turn ended with: the last agent message of Codex, or the result of a Claude Code turn."""
    if host == HOST_CODEX:
        texts = codex_messages(events)
        return texts[-1] if texts else ""
    result = transcript.result_event(events) or {}
    answer = result.get("result")
    return answer if isinstance(answer, str) else ""


def session_id(events: Sequence[Mapping[str, Any]], host: str) -> str | None:
    key, kind = ("thread_id", "thread.started") if host == HOST_CODEX else ("session_id", None)
    for event in events:
        if (kind is None or event.get("type") == kind) and isinstance(event.get(key), str) and event[key]:
            return str(event[key])
    return None


def turn_failed(events: Sequence[Mapping[str, Any]], host: str) -> bool:
    if host == HOST_CODEX:
        return any(event.get("type") in ("turn.failed", "error") for event in events)
    result = transcript.result_event(list(events)) or {}
    return not result or bool(result.get("is_error"))


def asks_question(answer: str, host: str) -> bool:
    """Recognize prose questions and requests to pick from a list of choices."""
    if host == HOST_CODEX:
        return scripted_user.has_question_line(answer)
    return scripted_user.ends_with_question(answer) or scripted_user.has_choice_request(answer)


def codex_question_before_title_stop(env: Mapping[str, str], session: str, final_message: str) -> str:
    """Recover the last final question interrupted by a title-only Stop continuation in this turn."""
    home = env.get("CODEX_HOME")
    if not home or not re.fullmatch(r"[a-zA-Z0-9-]+", session):
        return ""
    rollout = next(Path(home).glob(f"sessions/*/*/*/rollout-*-{session}.jsonl"), None)
    if rollout is None:
        return ""
    events = transcript.read_jsonl(rollout)
    start = next((i for i in range(len(events) - 1, -1, -1)
                  if events[i].get("type") == "event_msg" and events[i].get("payload", {}).get("type") == "task_started"), None)
    if start is None:
        return ""
    final, question, stop = "", "", None
    for index, event in enumerate(events[start + 1:], start + 1):
        message = event.get("payload", {})
        if event.get("type") != "response_item" or message.get("type") != "message":
            continue
        body = "\n".join(part.get("text", "") for part in message.get("content", []) if isinstance(part, dict))
        if message.get("role") == "assistant" and message.get("phase") == "final_answer":
            final = body
        elif message.get("role") == "user":
            question, stop = (final, index) if TITLE_STOP.match(body) and asks_question(final, HOST_CODEX) else ("", None)
            final = ""
    if stop is None or final.strip() != final_message.strip() or any(
        not (TITLE_STATUS.search(sentence) or WAITING_STATUS.search(sentence))
        for sentence in scripted_user.SENTENCE_BREAK.split(final.strip()) if sentence
    ):
        return ""
    calls = codex_calls.rollout_tool_calls(events[stop + 1:], "main", rollout.name)
    return question if all(TITLE_COMMAND.search(call["input"].get("command", "")) for call in calls) else ""


def merge(results: Sequence[ProcessResult]) -> ProcessResult:
    """One result for the whole conversation: the first start, the last end, the summed time, the last exit code."""
    first, last = results[0], results[-1]
    errors = [item.error for item in results if item.error]
    return ProcessResult(
        last.returncode, any(item.timed_out for item in results), sum(item.wall_seconds for item in results),
        first.started_at, last.ended_at, "; ".join(errors) or None, sum(item.orphans_killed for item in results),
        sum(item.leftover_killed for item in results), any(item.interrupted for item in results),
    )


def run_conversation(
    *, first_argv: Sequence[str], resume_argv: ResumeArgv, host: str, cwd: Path, env: Mapping[str, str], stream_path: Path,
    stderr_path: Path, wall_seconds: float, sigint_grace: float, sigterm_grace: float, sheet: scripted_user.Sheet,
    log_path: Path, interrupt: threading.Event | None = None, run_turn: TurnRunner = run_agent,
) -> ProcessResult:
    """Run the first turn and every resumed turn; return the merged result. The wall-clock limit covers all turns."""
    results: list[ProcessResult] = []
    argv, offset, begin = list(first_argv), 0, time.monotonic()
    follow_ups = iter(sheet.follow_ups)
    while True:
        remaining = wall_seconds - (time.monotonic() - begin)
        proc = run_turn(argv, cwd, env, stream_path, stderr_path, max(remaining, 1.0), sigint_grace, sigterm_grace,
                        interrupt=interrupt, append=bool(results))
        results.append(proc)
        events, offset = new_events(stream_path, offset)
        if proc.timed_out or proc.interrupted or proc.returncode != 0 or turn_failed(events, host):
            break
        answer = final_text(events, host)
        session = session_id(events, host) or session_id(new_events(stream_path, 0)[0], host)
        asked = scripted_user.load_log(log_path)
        if not session or len(asked) >= sheet.max_exchanges:
            break
        specification = None
        prior_question = ""
        if host == HOST_CODEX and not asks_question(answer, host):
            messages = codex_messages(events, include_blank=True)
            prior_question = codex_question_before_title_stop(env, session, messages[-1] if messages else "")
            answer = prior_question or answer
        if asks_question(answer, host):
            specification = prior_question or "\n\n".join(turn_texts(events, host)) or answer
            exchange = scripted_user.respond(sheet, answer, scripted_user.KIND_TEXT, specification,
                                             scripted_user.approved_before(asked), scripted_user.follow_up_count(asked))
        else:
            follow_up = next(follow_ups, None)
            if follow_up is None:
                break
            exchange = scripted_user.Exchange(scripted_user.KIND_FOLLOW_UP, answer, (), follow_up)
        scripted_user.log_exchange(log_path, exchange, specification if exchange.approval else None, cwd)
        if exchange.reply is None:
            break
        argv = resume_argv(session, exchange.reply)
    return merge(results)


def claude_resume(first_argv: Sequence[str]) -> ResumeArgv:
    """Resume a Claude Code session with the same flags: the prompt after `--` is replaced and `--resume` names the session."""
    flags = list(first_argv[:-2])
    return lambda session, reply: [*flags, "--resume", session, "--", reply]
