"""Manage Orca workspace names, tab title reminders, and cleanup for the current session.

It runs only in an Orca terminal, for the main session. It reads Orca, Git, and the transcript.

- At the session's first prompt (UserPromptSubmit), it closes never-used shell terminals beside its own terminal.
- After a session's Bash command that creates a worktree (`orca worktree create`, `orca orchestration worker-start`) or
  starts an agent in one (`orca terminal create`, `orca orchestration worker-start`), the command is recorded from the
  tool input (PostToolUse). At a prompt and at the end of a turn (UserPromptSubmit, Stop), when a recorded worktree is
  neither removed nor kept for good and no run is active, the hook starts the detached run in a process session of its
  own, so it returns within its time limit and the run survives the closing of the session's terminal. At the first
  event after a run ends the user gets one line (`systemMessage`) naming each removed and kept worktree, and the next
  prompt adds the same facts once to the session's context. The run requires `ORCA_USER_DATA_PATH`.
- A successful create response records the terminal identity. A turn end checks the recorded shells for closure.
- After the session renames its own terminal tab with a literal title (PostToolUse), that title is remembered, and each
  later prompt (UserPromptSubmit) gets one context line that names it, so the session can retitle when its work moves on.
- On the first prompt, after creating a worktree, and at Stop after a Git command that may change the branch, the
  hook sets the workspace name when eligible. A failed write falls back to a command the session can run.
- At Stop it also reminds a session that used a tool to title its tab once.

"""

from __future__ import annotations

import os
import sys

if __name__ == "__main__" and len(sys.argv) == 1 and not os.environ.get("ORCA_TERMINAL_HANDLE"):
    raise SystemExit(0)

import json
import re
import shlex
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import approval_state_store  # noqa: E402
import hook_runtime  # noqa: E402
import language_guard  # noqa: E402
import orca_cleanup_state  # noqa: E402
import orca_terminal_cleanup  # noqa: E402
from orca_cleanup_state import option_values  # noqa: E402
from orca_placement_hook import NAME_SEPARATOR, branch_name, orca_arguments  # noqa: E402
from required_checks_hook import git_subcommand, segments_of  # noqa: E402

NOT_A_PROMPT = (
    "<task-notification", "<local-command-", "<system-reminder", "<environment_context", "<user_instructions",
    "<turn_aborted", "# AGENTS.md instructions",
)
TICKET_KEY = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]+")
BRANCH_TICKET = re.compile(rf"(?<![A-Za-z0-9]){TICKET_KEY.pattern}(?![A-Za-z0-9])")
GIT_CHANGES = frozenset({"checkout", "switch", "commit", "branch"})
UNSAFE_IN_NAME = re.compile(r'["$`\\]')
CODEX_GIT = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?(commit|checkout|switch|branch)\b")
CODEX_COMMAND = re.compile(r'\bcmd"?\s*:\s*"((?:[^"\\]|\\.)*)"')
READ_TIMEOUT_SECONDS = 3
STATE_SUBDIRECTORY = "orca-status"
UNUSED_TERMINALS = "unused-terminals"
ASSISTANT_ENTRY = re.compile(rb'"type": ?"assistant"')
USER_ENTRY = re.compile(rb'"type": ?"user"')
RESPONSE_ITEM = re.compile(rb'"type": ?"response_item"')
TOOL_RESULT_BLOCK = re.compile(rb'"type": ?"tool_result"')
TAB_TITLE_LINE = (
    "Current Orca tab title: {title}. If this prompt asks about or for work the title does not name, such as another "
    "ticket, pull request, repository, document, or goal, retitle the tab before starting it. "
    "A follow-up, fix, review, merge, or question on the titled work keeps the title, as does one the user set."
)
TERMINAL_HANDLE_REFERENCES = frozenset({"$ORCA_TERMINAL_HANDLE", "${ORCA_TERMINAL_HANDLE}"})
ORCA_TERMINAL_MARKER = "ORCA_USER_DATA_PATH"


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


def inside(path: str, base: str) -> bool:
    base = os.path.normpath(base)
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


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


def orca_run(*arguments: str, timeout: float = READ_TIMEOUT_SECONDS) -> dict | None:
    """Run an `orca` command with `--json`; return its parsed result, or None when it failed or took too long."""
    try:
        result = subprocess.run(
            ["orca", *arguments, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        payload = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if result.returncode != 0 or not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    return payload


def naming_runner() -> orca_terminal_cleanup.Run:
    deadline = time.monotonic() + READ_TIMEOUT_SECONDS

    def run(*arguments: str, timeout: float = READ_TIMEOUT_SECONDS) -> dict | None:
        remaining = min(timeout, deadline - time.monotonic())
        return orca_run(*arguments, timeout=remaining) if remaining > 0 else None

    return run


def result_record(payload: dict | None, key: str):
    result = payload.get("result") if isinstance(payload, dict) else None
    return result.get(key) if isinstance(result, dict) else None


def worktree_record(record: object) -> dict | None:
    return record if isinstance(record, dict) and isinstance(record.get("id"), str) and record["id"] else None


def orca_worktree(run: orca_terminal_cleanup.Run) -> dict | None:
    return worktree_record(result_record(run("worktree", "current"), "worktree"))


def status_path(session_id: object) -> Path | None:
    key = approval_state_store.session_key(session_id)
    return approval_state_store.state_dir().parent / STATE_SUBDIRECTORY / f"{key}.json" if key else None


@dataclass
class State:
    """One session's memory: fired fingerprints, its tab title, and the worktrees and terminals it created."""

    path: Path | None
    fired: set[str] = field(default_factory=set)
    tab_title: str | None = None
    creates: list[dict] = field(default_factory=list)
    agents: list[dict] = field(default_factory=list)
    terminals: list[dict] = field(default_factory=list)
    cwd: str | None = None
    checked_workspace: list[str] | None = None
    checked_path: str | None = None
    named_creations: list[str] = field(default_factory=list)
    seq: int = 0
    shown_user: int = 0
    shown_context: int = 0

    @classmethod
    def load(cls, session_id: object) -> State:
        return cls.read(status_path(session_id))

    @classmethod
    def read(cls, path: Path | None) -> State:
        state = cls(path)
        if path is None:
            return state
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return state
        if not isinstance(data, dict):
            return state
        fired = data.get("fired")
        state.fired = {item for item in fired if isinstance(item, str)} if isinstance(fired, list) else set()
        if isinstance(data.get("tab_title"), str):
            state.tab_title = data["tab_title"]
        for name in ("creates", "agents", "terminals"):
            if isinstance(data.get(name), list):
                setattr(state, name, [item for item in data[name] if isinstance(item, dict)])
        if isinstance(data.get("cwd"), str):
            state.cwd = data["cwd"]
        checked = data.get("checked_workspace")
        if isinstance(checked, list) and len(checked) == 2 and all(isinstance(item, str) for item in checked):
            state.checked_workspace = checked
        if isinstance(data.get("checked_path"), str):
            state.checked_path = data["checked_path"]
        named = data.get("named_creations")
        if isinstance(named, list):
            state.named_creations = [item for item in named if isinstance(item, str)]
        for name in ("seq", "shown_user", "shown_context"):
            value = data.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                setattr(state, name, int(value))
        return state

    def save(self) -> bool:
        """Write the state; report False when that fails, so the caller passes instead of repeating."""
        if self.path is None:
            return True
        data = {
            "fired": sorted(self.fired),
            "tab_title": self.tab_title,
            "creates": self.creates,
            "agents": self.agents,
            "terminals": self.terminals,
            "cwd": self.cwd,
            "checked_workspace": self.checked_workspace,
            "checked_path": self.checked_path,
            "named_creations": self.named_creations,
            "seq": self.seq,
            "shown_user": self.shown_user,
            "shown_context": self.shown_context,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".orca-status-", dir=self.path.parent)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False)
            os.replace(temporary, self.path)
            cutoff = time.time() - approval_state_store.RETENTION_SECONDS
            for other in self.path.parent.glob("*.json"):
                if other != self.path and other.stat().st_mtime < cutoff:
                    other.unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def mark(self, fingerprint: str) -> bool:
        self.fired.add(fingerprint)
        return self.save()


def response_text(event: dict) -> str:
    response = event.get("tool_response")
    if isinstance(response, dict):
        return "\n".join(str(response.get(name) or "") for name in ("stdout", "output") if response.get(name))
    return response if isinstance(response, str) else ""


def creation_result(event: dict) -> tuple[dict, bool] | None:
    output = response_text(event).strip()
    if output.startswith("Chunk ID:"):
        header, marker, output = output.partition("\nOutput:\n")
        if not marker:
            header, marker, output = header.partition("\nFinal output:\n")
        if not marker or not re.search(r"(?m)^Process exited with code 0$", header):
            return None
    try:
        payload = json.loads(output)
    except ValueError:
        return None
    result = payload.get("result") if isinstance(payload, dict) and payload.get("ok") is True else None
    if not isinstance(result, dict):
        return None
    replay = any(
        isinstance(item, dict) and any(item.get(key) for key in ("replayed", "joined", "replayOnly"))
        for item in (payload, result, result.get("receipt"))
    )
    return result, replay


def terminal_runner(run: orca_terminal_cleanup.Run, environment: str | None) -> orca_terminal_cleanup.Run:
    if not environment:
        return run
    return lambda *args: run(*args, "--environment", environment)


def terminal_identity(terminal: object) -> dict | None:
    keys = ("handle", "ptyId", "worktreeId")
    if isinstance(terminal, dict) and all(isinstance(terminal.get(key), str) and terminal[key] for key in keys):
        return {key: terminal[key] for key in keys}
    return None


def record_terminal(event: dict, state: State) -> None:
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if state.path is None or event.get("tool_name") != "Bash" or not isinstance(command, str) or "orca" not in command:
        return
    segments = segments_of(command)
    args = orca_arguments(segments[0]) if len(segments) == 1 else None
    if not args or args[:2] not in (["terminal", "create"], ["worktree", "create"]):
        return
    if orca_cleanup_state.has_option(args, "--pairing-code"):
        return
    environment = orca_cleanup_state.literal(orca_cleanup_state.last_value(args, "--environment"))
    if environment is None and orca_cleanup_state.has_option(args, "--environment"):
        return
    creation = creation_result(event)
    if creation is None:
        return
    result, replay = creation
    worktree = worktree_record(result.get("worktree")) if args[0] == "worktree" else None
    if replay or orca_cleanup_state.has_option(args, "--retry-request", "--retry-launch"):
        if worktree is not None:
            record = owned_record(state, worktree["id"], first=True)
            if record is not None and record.get("environment") == environment:
                record["first"] = False
                state.save()
        return
    run = terminal_runner(naming_runner(), environment)
    first = False
    if args[0] == "worktree":
        if worktree is None or worktree.get("isMainWorktree") is not False:
            return
        rows = orca_terminal_cleanup.worktree_terminals(run, worktree["id"])
        if rows is None or len(rows) != 1:
            return
        terminal = rows[0]
        host = worktree.get("executionHostId") or orca_cleanup_state.last_value(args, "--host")
        terminal_receipt = result.get("terminal")
        opened = terminal_receipt.get("handle") if isinstance(terminal_receipt, dict) else result.get("terminalHandle")
        if opened is not None and opened != terminal.get("handle"):
            return
        first = (
            not orca_cleanup_state.has_option(args, "--agent")
            and isinstance(terminal.get("executionHostId"), str) and bool(terminal["executionHostId"].strip())
            and terminal["executionHostId"] != "runtime:unresolved-owner"
            and (host is None or terminal["executionHostId"] == host)
        )
    else:
        terminal = result.get("terminal")
        if isinstance(terminal, dict) and not terminal_identity(terminal):
            handle = terminal.get("handle")
            if not isinstance(handle, str) or not handle or handle == os.environ.get("ORCA_TERMINAL_HANDLE"):
                return
            shown = result_record(run("terminal", "show", "--terminal", handle), "terminal")
            if not isinstance(shown, dict) or any(
                terminal.get(key) is not None and shown.get(key) != terminal[key]
                for key in ("handle", "ptyId", "worktreeId", "executionHostId")
            ):
                return
            terminal = shown
    identity = terminal_identity(terminal)
    if identity is None or identity["handle"] == os.environ.get("ORCA_TERMINAL_HANDLE"):
        return
    if any(terminal_identity(row) == identity for row in state.terminals):
        return
    state.terminals = [*state.terminals, {
        **identity, "sessionId": state.path.stem, "executionHostId": terminal.get("executionHostId"),
        "environment": environment, "first": first,
    }][-orca_cleanup_state.MAX_RECORDS:]
    state.save()


def owned_record(state: State, target: str, first: bool = False) -> dict | None:
    if state.path is None:
        return None
    key = "worktreeId" if first else "handle"
    matches = [
        row for row in state.terminals
        if terminal_identity(row) and row.get("sessionId") == state.path.stem
        and row[key] == target and (not first or row.get("first") is True)
    ]
    return matches[0] if len(matches) == 1 else None


def close_recorded(state: State, record: dict, run: orca_terminal_cleanup.Run, first: bool = False) -> bool:
    if record.get("keep"):
        return False
    run = terminal_runner(run, record.get("environment"))
    rows = orca_terminal_cleanup.worktree_terminals(run, record["worktreeId"])
    if rows is None or (first and len(rows) != 1):
        return False
    handle = record["handle"]
    matches = [row for row in rows if row["handle"] == handle]
    if not matches and not first:
        state.terminals.remove(record)
        state.save()
        return False
    if len(matches) != 1 or not orca_terminal_cleanup.owned_shell(matches[0], record):
        return False
    idle = (orca_terminal_cleanup.never_used(run, handle, record["ptyId"]) if first else
            orca_terminal_cleanup.idle_shell(run, handle, record["ptyId"]))
    if not idle:
        return False
    closed = run("terminal", "close", "--terminal", handle)
    if closed is None or closed.get("ok") is not True or result_record(closed, "closed") == 0:
        return False
    state.terminals.remove(record)
    state.save()
    return True


def keep_mentioned_terminals(event: dict, state: State) -> None:
    message = event.get("last_assistant_message")
    if not isinstance(message, str):
        return
    kept = False
    for row in state.terminals:
        handle = row.get("handle")
        if isinstance(handle, str) and handle and not row.get("keep") and re.search(
            rf"(?<![\w-]){re.escape(handle)}(?![\w-])", message
        ):
            row["keep"] = True
            kept = True
    if kept:
        state.save()


def literal_rename_title(command: str) -> str | None:
    """Return the title that the last `orca terminal rename` of this session's own terminal sets, if readable."""
    handle = os.environ.get("ORCA_TERMINAL_HANDLE")
    found = None
    for tokens in segments_of(command):
        arguments = orca_arguments(tokens)
        if arguments is None:
            continue
        if [token for token in arguments if not token.startswith("-")][:2] != ["terminal", "rename"]:
            continue
        terminals, titles = option_values(arguments, "--terminal"), option_values(arguments, "--title")
        if not terminals or not titles or not (terminals[-1] in TERMINAL_HANDLE_REFERENCES or terminals[-1] == handle):
            continue
        title = " ".join(titles[-1].split())
        if title and "$" not in title and "`" not in title:
            found = title
    return found


def rename_confirmed(output: str, title: str) -> bool:
    """True when the output holds the JSON of an `orca terminal rename` that set `title`: result.rename.title."""
    decoder = json.JSONDecoder()
    index = output.find("{")
    while index != -1:
        try:
            data, end = decoder.raw_decode(output, index)
        except ValueError:
            index = output.find("{", index + 1)
            continue
        result = data.get("result") if isinstance(data, dict) else None
        rename = result.get("rename") if isinstance(result, dict) else None
        if isinstance(rename, dict) and isinstance(rename.get("title"), str):
            if " ".join(rename["title"].split()) == title:
                return True
        index = output.find("{", end)
    return False


def record_title(command: str, state: State, output: str) -> None:
    title = literal_rename_title(command)
    if title is not None and title != state.tab_title and rename_confirmed(output, title):
        state.tab_title = title
        state.save()


def title_context(state: State) -> dict | None:
    if not state.tab_title:
        return None
    line = TAB_TITLE_LINE.format(title=state.tab_title)
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": line}}


RENAME_COMMAND = '`orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "<ticket key> <short summary>" --json`'
END_TURN = "then end the turn without repeating the reply."
R4_REASON = f"This session's terminal tab has no title for its task. Run {RENAME_COMMAND}, {END_TURN}"


def set_name_command(worktree: dict, name: str) -> str | None:
    """Return the `orca worktree set` command for `name`, or None when it would not run as one shell command."""
    selector = f"id:{worktree['id']}"
    if re.search(r"[\x00-\x1f\x7f`]", selector + name) or UNSAFE_IN_NAME.search(name):
        return None
    command = f'orca worktree set --worktree {shlex.quote(selector)} --display-name "{name}" --json'
    expected = ["orca", "worktree", "set", "--worktree", selector, "--display-name", name, "--json"]
    try:
        return f"`{command}`" if shlex.split(command) == expected else None
    except ValueError:
        return None


def repository_folder(worktree: dict, run: orca_terminal_cleanup.Run) -> str | None:
    repos = result_record(run("repo", "list"), "repos")
    if not isinstance(repos, list) or not worktree.get("repoId"):
        return None
    for repo in repos:
        if isinstance(repo, dict) and repo.get("id") == worktree["repoId"]:
            path = repo.get("path")
            return os.path.basename(path.rstrip("/")) if isinstance(path, str) else None
    return None


def other_agent(payload: dict | None, worktree: dict, *, scoped: bool) -> bool:
    terminals = result_record(payload, "terminals")
    count = result_record(payload, "totalCount")
    if not isinstance(terminals, list) or result_record(payload, "truncated") is True:
        return True
    if (isinstance(count, int) and count > len(terminals)) or any(
        not isinstance(row, dict) or not isinstance(row.get("handle"), str) for row in terminals
    ):
        return True
    own = os.environ.get("ORCA_TERMINAL_HANDLE")
    for row in terminals:
        if row["handle"] == own or (not scoped and row.get("worktreeId") not in (None, worktree["id"])):
            continue
        process = row.get("process")
        if row.get("agentIdentity") or (
            orca_cleanup_state.starts_agent(process) if isinstance(process, str) else bool(process)
        ):
            return True
    return False


def update_name(worktree: dict, run: orca_terminal_cleanup.Run, *,
                terminals: Callable[[], dict | None] | None = None) -> str | None:
    branch = branch_name(worktree.get("branch"))
    if not branch or worktree.get("kind") == "folder":
        return None
    name = worktree.get("displayName")
    if not isinstance(name, str):
        return None
    path = worktree.get("path")
    folder_name = os.path.basename(path.rstrip("/")) if isinstance(path, str) else ""
    folded_branch = branch.casefold()
    defaults = {folder_name.casefold(), folded_branch, folded_branch.replace("/", "-"), folded_branch.rsplit("/", 1)[-1]}
    default = worktree.get("displayNameMode") == "automatic" or name.casefold() in defaults
    if not default and NAME_SEPARATOR not in name:
        return None
    folder = repository_folder(worktree, run)
    if not folder:
        return None
    prefix = folder + NAME_SEPARATOR
    if not default:
        suffix = name.removeprefix(prefix)
        if suffix == name or not suffix or TICKET_KEY.fullmatch(suffix):
            return None
    ticket = BRANCH_TICKET.search(branch) if not worktree.get("isMainWorktree") else None
    new_name = prefix + (ticket[0] if ticket else branch)
    if name == new_name:
        return None
    selector = f"id:{worktree['id']}"
    scoped = terminals is None
    listing = run("terminal", "list", "--worktree", selector) if scoped else terminals()
    if other_agent(listing, worktree, scoped=scoped):
        return None
    if run("worktree", "set", "--worktree", selector, "--display-name", new_name) is not None:
        return None
    return set_name_command(worktree, new_name)


def check_current_name(state: State, run: orca_terminal_cleanup.Run, *,
                       terminals: Callable[[], dict | None] | None = None) -> str | None:
    worktree = orca_worktree(run)
    if worktree is None:
        return None
    checked = [worktree["id"], branch_name(worktree.get("branch"))]
    if checked == state.checked_workspace:
        return None
    state.checked_workspace = checked
    path = worktree.get("path")
    state.checked_path = path if isinstance(path, str) else None
    return update_name(worktree, run, terminals=terminals) if state.save() else None


def branch_unchanged(state: State, cwd: object) -> bool:
    path = state.checked_path
    if not (path and state.checked_workspace and state.checked_workspace[1]
            and isinstance(cwd, str) and inside(os.path.realpath(cwd), os.path.realpath(path))
            and os.path.exists(os.path.join(path, ".git"))):
        return False
    try:
        result = subprocess.run(
            ["git", "-C", path, "symbolic-ref", "--quiet", "HEAD"],
            capture_output=True, text=True, timeout=READ_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return result.returncode == 0 and result.stdout.rstrip("\n") == f"refs/heads/{state.checked_workspace[1]}"


def evaluate(turns: list[Turn], state: State, cwd: object) -> str | None:
    needs_rename = (
        any(turn.tools for turn in turns)
        and not state.tab_title
        and not any(turn.rename for turn in turns)
        and "R4" not in state.fired
    )
    command = None
    if turns[-1].git_change and not branch_unchanged(state, cwd):
        command = check_current_name(state, naming_runner())
    if command:
        both = needs_rename and state.mark("R4")
        return (
            f"This workspace needs a name for its current branch. Run {command}"
            f"{f' and {RENAME_COMMAND}' if both else ''}, {END_TURN}"
        )
    if needs_rename and state.mark("R4"):
        return R4_REASON
    return None


def applies(event: object) -> bool:
    if not os.environ.get("ORCA_TERMINAL_HANDLE"):
        return False
    if os.environ.get("HEI5ENBUG_ASSIGNED_ROLE") or os.environ.get("HEI5ENBUG_PARENT_SESSION"):
        return False
    return isinstance(event, dict) and not event.get("agent_id")


def record_own_rename(event: dict, state: State) -> None:
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    command = tool_input.get("command")
    if event.get("tool_name") == "Bash" and isinstance(command, str) and "rename" in command:
        record_title(command, state, response_text(event))


def record_creations(event: dict, state: State) -> tuple[str, list[dict]] | None:
    """Remember the worktrees and agent sessions a Bash command of this session creates, from its tool input."""
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    command = tool_input.get("command")
    if event.get("tool_name") != "Bash" or not isinstance(command, str) or "orca" not in command:
        return
    creates, agents = orca_cleanup_state.parse_command(command)
    if not creates and not agents:
        return
    start, end = orca_cleanup_state.window_of(time.time(), event.get("duration_ms"))
    for item in creates:
        state.seq += 1
        state.creates.append({**item, "seq": state.seq, "start": start, "end": end})
    state.agents.extend(agents)
    state.creates = state.creates[-orca_cleanup_state.MAX_RECORDS :]
    state.agents = state.agents[-orca_cleanup_state.MAX_RECORDS :]
    if isinstance(event.get("cwd"), str):
        state.cwd = event["cwd"]
    state.save()
    return command, creates


def name_created_worktree(event: dict, state: State, recorded: tuple[str, list[dict]] | None) -> str | None:
    if not recorded:
        return None
    command, creates = recorded
    if len(creates) != 1 or creates[0]["worker"]:
        return None
    arguments = next(args for tokens in segments_of(command) if (args := orca_arguments(tokens)) is not None
                     and [token for token in args if not token.startswith("-")][:2] == ["worktree", "create"])
    if orca_cleanup_state.has_option(
        arguments, "--environment", "--pairing-code", "--retry-request", "--retry-launch", "--help", "-h"
    ):
        return None
    name = orca_cleanup_state.literal(orca_cleanup_state.last_value(arguments, "--name"))
    if not name:
        return None
    run = naming_runner()
    output = response_text(event)
    try:
        payload = json.loads(output)
    except ValueError:
        payload = None
    if isinstance(payload, dict) and payload.get("ok") is False:
        return None
    creation = state.creates[-1]
    created_record = worktree_record(result_record(payload, "worktree"))
    if created_record:
        if created_record.get("isMainWorktree") is not False:
            return None
        selector = f"id:{created_record['id']}"
        worktree = worktree_record(result_record(run("worktree", "show", "--worktree", selector), "worktree"))
        if worktree is None or worktree["id"] != created_record["id"]:
            return None
    else:
        repo = creates[0]["repo"]
        if not repo and orca_cleanup_state.has_option(arguments, "--repo", "--project", "--project-host-setup"):
            return None
        if not repo:
            current = orca_worktree(run)
            repo_id = current.get("repoId") if current else None
            if not isinstance(repo_id, str) or not repo_id:
                return None
            repo = f"id:{repo_id}"
        rows = result_record(run("worktree", "list", "--repo", repo), "worktrees")
        matches = [
            row for row in rows
            if worktree_record(row) and not row.get("isMainWorktree") and row.get("displayName") == name
            and orca_cleanup_state.created_during(row, creation)
        ] if isinstance(rows, list) else []
        worktree = matches[0] if len(matches) == 1 else None
    if (worktree is None or worktree.get("isMainWorktree") is not False
            or not orca_cleanup_state.created_during(worktree, creation)):
        return None
    key = f"{worktree['id']}\t{worktree['lineage']['createdAt']}"
    if key in state.named_creations:
        return None
    state.named_creations = [*state.named_creations, key][-orca_cleanup_state.MAX_RECORDS:]
    return update_name(worktree, run) if state.save() else None


def cleanup_step(name: str, event: dict, state: State) -> tuple[str | None, str | None]:
    """Start due worktree or shell cleanup and return the worktree notices for the user and the next prompt."""
    close_terminals = name == "Stop" and any(not row.get("keep") for row in state.terminals)
    if state.path is None or not (state.creates or close_terminals):
        return None, None
    cwd = event.get("cwd")
    if isinstance(cwd, str) and cwd != state.cwd:
        state.cwd = cwd
        state.save()
    results = orca_cleanup_state.read_results(orca_cleanup_state.result_path(state.path))
    if (
        name in ("Stop", "UserPromptSubmit")
        and os.environ.get(ORCA_TERMINAL_MARKER)
        and (close_terminals or orca_cleanup_state.needs_run(state.creates, len(state.agents), results))
    ):
        orca_cleanup_state.start_run(state.path, close_terminals=close_terminals)
    if orca_cleanup_state.run_active(state.path):
        return None, None
    user = orca_cleanup_state.unseen_notices(results, state.shown_user)
    context = orca_cleanup_state.unseen_notices(results, state.shown_context) if name == "UserPromptSubmit" else []
    if user:
        state.shown_user = max(item["seq"] for item in user)
    if context:
        state.shown_context = max(item["seq"] for item in context)
    if user or context:
        state.save()
    return (
        orca_cleanup_state.notice_line(user) if user else None,
        orca_cleanup_state.notice_line(context) if context else None,
    )


def with_notices(output: dict | None, name: str, user: str | None, context: str | None) -> dict | None:
    if user:
        output = {**(output or {}), "systemMessage": user}
    if context:
        specific = dict((output or {}).get("hookSpecificOutput") or {"hookEventName": name})
        specific["additionalContext"] = "\n".join(filter(None, [specific.get("additionalContext"), context]))
        output = {**(output or {}), "hookSpecificOutput": specific}
    return output


def handle_stop(event: dict, state: State) -> dict | None:
    if event.get("stop_hook_active") is True or not isinstance(event.get("transcript_path"), str):
        return None
    turns = read_turns(event["transcript_path"])
    if not turns:
        return None
    reason = evaluate(turns, state, event.get("cwd"))
    if not reason:
        return None
    if language_guard.detect_host() == "claude":
        return {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": reason}}
    return {"decision": "block", "reason": reason}


def first_prompt(state: State) -> str | None:
    handle = os.environ.get("ORCA_TERMINAL_HANDLE")
    if not handle or state.path is None or UNUSED_TERMINALS in state.fired or not state.mark(UNUSED_TERMINALS):
        return None
    listing = []

    def run(*arguments: str, timeout: float = READ_TIMEOUT_SECONDS) -> dict | None:
        if arguments != ("terminal", "list"):
            return orca_run(*arguments, timeout=timeout)
        if not listing:
            listing.append(orca_run(*arguments, timeout=timeout))
        return listing[0]

    orca_terminal_cleanup.close_unused(run, handle)
    naming = naming_runner()
    return check_current_name(state, naming, terminals=lambda: run("terminal", "list"))


def handle(event: object) -> dict | None:
    if not applies(event):
        return None
    name = event.get("hook_event_name")
    if name not in ("Stop", "PostToolUse", "UserPromptSubmit"):
        return None
    path = status_path(event.get("session_id"))
    if path is None:
        return handle_event(name, event, State(None))
    with orca_cleanup_state.status_lock(path):
        return handle_event(name, event, State.read(path))


def handle_event(name: str, event: dict, state: State) -> dict | None:
    command = None
    if name == "Stop":
        keep_mentioned_terminals(event, state)
        output = handle_stop(event, state)
    elif name == "PostToolUse":
        record_terminal(event, state)
        record_own_rename(event, state)
        command = name_created_worktree(event, state, record_creations(event, state))
        output = None
    else:
        command = first_prompt(state)
        output = title_context(state)
    user, context = cleanup_step(name, event, state)
    notice = f"This workspace needs a name for its current branch. Run {command}." if command else None
    return with_notices(output, name, user, "\n".join(filter(None, [notice, context])))


def terminal_action(verb: str, target: str) -> int:
    from approval_state_grants import parent_link

    session = parent_link(os.environ)
    if not session or not applies({}):
        return 1
    path = status_path(session.partition(":")[2])
    if path is None:
        return 1
    with orca_cleanup_state.status_lock(path):
        state = State.read(path)
        first = verb == "close-first"
        record = owned_record(state, target, first)
        if record is None:
            return 1
        if verb == "keep-terminal":
            record["keep"] = True
            return 0 if state.save() else 1
        return 0 if close_recorded(state, record, naming_runner(), first) else 1


def main() -> int:
    if len(sys.argv) > 1:
        if len(sys.argv) == 3 and sys.argv[1] in ("close-first", "close-terminal", "keep-terminal"):
            return terminal_action(sys.argv[1], sys.argv[2])
        return 2
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    try:
        output = handle(event)
    except Exception as error:
        hook_runtime.report_error("orca_status_hook.py", error)
        output = None
    if output is not None:
        print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(hook_runtime.run("orca_status_hook.py", main))
