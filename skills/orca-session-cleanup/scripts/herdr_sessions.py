#!/usr/bin/env python3
"""Read the agent sessions of a running Herdr core for the overview, or act on one approved terminal.

The overview reads only this machine's terminals and never starts a core. An action names the terminal with its creation time,
so that it never reaches another terminal that got the same address. It prints one JSON object per terminal and exits 0 when
every action is confirmed, 1 otherwise, and 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import herdr_core  # noqa: E402
import herdr_marker  # noqa: E402
import herdr_session_exit  # noqa: E402
import herdr_terminals  # noqa: E402
import herdr_window  # noqa: E402

AGENTS = ("claude", "codex")
LIST_SECONDS = 10.0
TAIL_BYTES = 512 * 1024
SCREEN_LINES = 12
SLEEP_LABEL = "sleep"
CLASSES = {"blocked": "needs you", "working": "working", "error": "stalled"}
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def agent_of(shown: dict) -> str | None:
    front = shown.get("foreground") if isinstance(shown.get("foreground"), dict) else {}
    words = [front.get("name"), *(front.get("argv") or [])[:1], *(shown.get("argv") or [])[:1]]
    names = {os.path.basename(str(word)).lstrip("-") for word in words if word}
    return next((agent for agent in AGENTS if agent in names), None)


def first_process(shown: dict) -> bool:
    """Whether the agent is the terminal's own program, so that the terminal ends with it."""
    front = shown.get("foreground")
    return not isinstance(front, dict) or front.get("pid") == shown.get("pid")


def text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return " ".join(part["text"] for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str))


def last_message(path: str) -> str:
    """The last text the agent wrote in a Claude Code transcript or a Codex rollout."""
    try:
        with open(path, "rb") as stream:
            stream.seek(max(0, os.path.getsize(path) - TAIL_BYTES))
            lines = stream.read().decode(errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("isSidechain") is True:
            continue
        body = record.get("message") if record.get("type") == "assistant" else record.get("payload")
        if isinstance(body, dict) and body.get("role") == "assistant" and (text := text_of(body.get("content"))).strip():
            return text
    return ""


def memory_by_process(runner) -> dict[int, tuple[int, int]]:
    code, output, _ = runner(["ps", "-axo", "pid=,ppid=,rss="])
    rows = [line.split() for line in output.splitlines()] if code == 0 else []
    return {int(row[0]): (int(row[1]), int(row[2])) for row in rows if len(row) == 3 and all(word.isdigit() for word in row)}


def tree_mb(processes: dict[int, tuple[int, int]], pid: object) -> int | None:
    if pid not in processes:
        return None
    total, waiting = 0, [pid]
    while waiting:
        current = waiting.pop()
        total += processes[current][1]
        waiting.extend(child for child, (parent, _) in processes.items() if parent == current)
    return round(total / 1024)


def folder_facts(runner, folder: str | None) -> dict:
    """The repository, branch, and worktree of a folder; only the folder when Git does not know it."""
    facts = {"repo": None, "repo_path": None, "display_name": None, "branch": None, "path": folder, "is_main_worktree": False}
    if not folder:
        return facts
    code, output, _ = runner(["git", "-C", folder, "rev-parse", "--show-toplevel", "--path-format=absolute", "--git-common-dir", "--git-dir"])
    lines = output.splitlines()
    if code or len(lines) != 3:
        return facts
    code, branch, _ = runner(["git", "-C", folder, "symbolic-ref", "--short", "-q", "HEAD"])
    main = Path(lines[1]).parent if Path(lines[1]).name == ".git" else Path(lines[1])
    return {**facts, "repo": main.name, "repo_path": str(main), "path": lines[0], "branch": branch.strip() or None if code == 0 else None,
            "is_main_worktree": os.path.realpath(lines[1]) == os.path.realpath(lines[2])}


def actions(row: dict, parent_works: bool) -> list[str]:
    """What may be offered for a Herdr session, before its class is judged from the last message."""
    if row["is_current"] or parent_works:
        return []
    if row["state"] == "blocked":
        return ["answer"]
    title = ["retitle"] if row["tab_id"] else []
    if row["state"] == "working":
        return title
    sleep = ["sleep"] if row["stays_open"] and row["conversation_id"] else []
    remove = ["clean up"] if row["repo"] and not row["is_main_worktree"] else []
    return ["continue", *sleep, "end and clean up", *remove, *title]


def session_row(shown: dict, runner, now_ms: int, current: str | None, processes: dict) -> dict:
    marker = herdr_marker.read(herdr_marker.identity(shown)) or {}
    transcript = marker.get("transcript_path") if isinstance(marker.get("transcript_path"), str) else ""
    found = UUID.findall(Path(transcript).stem) if transcript else []
    message, source = last_message(transcript) if transcript else "", "transcript"
    if not message.strip():
        message, source = "\n".join([line for line in herdr_session_exit.screen_of(shown["address"]) if line.strip()][-SCREEN_LINES:]), "screen"
    front = shown.get("foreground") if isinstance(shown.get("foreground"), dict) else {}
    state, since = herdr_core.status_of(shown), shown.get("status_ms")
    return {
        "app": "herdr", **folder_facts(runner, front.get("cwd") or shown.get("cwd")), "terminal_handle": shown["address"],
        "created_ms": shown.get("created_ms"), "name": shown.get("name"), "agent_type": agent_of(shown), "state": state,
        "class": CLASSES.get(str(state)), "minutes_in_state": max(0, (now_ms - since) // 60000) if type(since) is int and since else None,
        "last_assistant_message": message, "message_source": source, "conversation_id": found[-1] if found else None,
        "memory_mb": tree_mb(processes, shown.get("pid")), "parent": shown.get("parent"), "stays_open": not first_process(shown),
        "tab_id": herdr_window.tab_of(shown["address"]), "is_current": shown["address"] == current,
    }


def read(runner, now_ms: int, env: dict, tail) -> dict:
    """The Herdr part of the overview. `tail` shortens a message as the Orca rows do."""
    empty = {"sessions": [], "finished": [], "sleeping": [], "warnings": []}
    if not herdr_core.running():
        return {**empty, "app": {"running": False}}
    listing = herdr_core.read_json("ls", "--all", timeout=LIST_SECONDS)
    items = listing.get("terminals") if listing else None
    if not isinstance(items, list):
        return {**empty, "app": {"running": True, "read": False, "reason": "Herdr did not list its terminals"}}
    local = [item["address"] for item in items if isinstance(item, dict) and isinstance(item.get("address"), str) and "/" not in item["address"]]
    records = [(address, herdr_core.terminal(address, timeout=herdr_core.PATIENT_SECONDS)) for address in local]
    warnings = [f"Herdr did not describe terminal {address}" for address, shown in records if shown is None]
    if len(local) < len(items):
        warnings.append(f"{len(items) - len(local)} Herdr terminals on other machines were not read")
    shown_all = [shown for _, shown in records if shown is not None]
    live = [shown for shown in shown_all if shown.get("state") == "live"]
    agents = [shown for shown in live if herdr_core.status_of(shown) or agent_of(shown)]
    processes = memory_by_process(runner) if agents else {}
    rows = [session_row(shown, runner, now_ms, env.get("HC_TERMINAL_ID"), processes) for shown in agents]
    by_address = {row["terminal_handle"]: row for row in rows}
    for row in rows:
        parent = by_address.get(row["parent"])
        row["helper_of"] = row["parent"] if parent else None
        row["last_assistant_message"] = tail(row["last_assistant_message"])
        row["actions"] = actions(row, parent is not None and parent["state"] == "working")
    finished = [{key: shown.get(key) for key in ("address", "created_ms", "name", "exit_code")} for shown in shown_all if shown.get("state") == "finished"]
    sleeping = [{"address": shown["address"], "name": shown.get("name"), "resume_command": resume_command(shown)}
                for shown in live if shown not in agents and isinstance(shown.get("labels"), dict) and SLEEP_LABEL in shown["labels"]]
    return {"sessions": rows, "finished": finished, "sleeping": sleeping, "warnings": warnings, "app": {"running": True, "read": True}}


def resume_command(shown: dict) -> str:
    host = (herdr_marker.read(herdr_marker.identity(shown)) or {}).get("host")
    return f"{'codex resume' if host == 'codex' else 'claude --resume'} {shown['labels'][SLEEP_LABEL]}"


def same(address: str, created_ms: int) -> dict | None:
    shown = herdr_core.terminal(address, timeout=herdr_core.PATIENT_SECONDS)
    return shown if shown is not None and shown.get("created_ms") == created_ms else None


def label(address: str, value: str) -> bool:
    try:
        return subprocess.run(["hc", "label", address, value], stdin=subprocess.DEVNULL, capture_output=True, timeout=LIST_SECONDS, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def act(action: str, address: str, created_ms: int) -> dict:
    """Run one approved action and report what is confirmed."""
    if address == os.environ.get("HC_TERMINAL_ID"):
        return {"status": "kept", "reason": "this is the current session"}
    shown = same(address, created_ms)
    if shown is None:
        return {"status": "kept", "reason": "the terminal is gone or another one has its address"}
    if action == "remove-finished":
        if shown.get("state") != "finished":
            return {"status": "kept", "reason": "its program still runs"}
        return {"status": "removed"} if herdr_terminals.remove(address, live=False) else {"status": "unverified", "reason": "Herdr did not confirm the removal"}
    marker = herdr_marker.read(herdr_marker.identity(shown)) or {}
    found = UUID.findall(Path(str(marker.get("transcript_path") or "")).stem)
    if action == "sleep" and (first_process(shown) or not found):
        reason = "the terminal ends with its agent" if first_process(shown) else "its conversation ID is unknown"
        return {"status": "kept", "reason": reason}
    if herdr_core.status_of(shown) not in (None, "idle", "done"):
        return {"status": "kept", "reason": f"the agent reports {herdr_core.status_of(shown)}"}
    if not herdr_session_exit.exit_agent(address, False):
        return {"status": "unverified", "reason": "the exit was not confirmed; read the terminal's screen"}
    if action == "sleep":
        if label(address, f"{SLEEP_LABEL}={found[-1]}"):
            return {"status": "asleep", "conversation_id": found[-1]}
        return {"status": "unverified", "reason": "the agent ended, but the label was not written", "conversation_id": found[-1]}
    after = same(address, created_ms)
    if after is None or not herdr_terminals.remove(address, live=after.get("state") != "finished"):
        return {"status": "unverified", "reason": "the agent ended, but its terminal is still open"}
    return {"status": "ended"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("sleep", "end", "remove-finished"):
        mode.add_argument(f"--{name}", dest=name, action="append", nargs=2, metavar=("TERMINAL", "CREATED_MS"))
    chosen = {name: rows for name, rows in vars(parser.parse_args()).items() if rows}
    action, rows = next(iter(chosen.items()))
    if any(not created.isdigit() for _, created in rows):
        parser.error("CREATED_MS is the created_ms of the row")
    if not herdr_core.running():
        parser.error("no Herdr core runs")
    results = {address: act(action, address, int(created)) for address, created in rows}
    print(json.dumps(results, ensure_ascii=False))
    return int(any(item["status"] in ("kept", "unverified") for item in results.values()))


if __name__ == "__main__":
    sys.exit(main())
