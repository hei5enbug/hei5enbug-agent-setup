"""Handle held Orca mail, workspace names, tab title reminders, and cleanup.

Workspace and terminal management runs only in an Orca terminal, for the main session. In a Herdr terminal,
`herdr_status.py` handles the same events with the same state file.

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

if (__name__ == "__main__" and len(sys.argv) == 1
        and not (os.environ.get("ORCA_TERMINAL_HANDLE") or os.environ.get("ORCA_CLI_COMMAND")
                 or os.environ.get("HC_TERMINAL_ID"))):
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
import session_app  # noqa: E402
from orca_cleanup_state import option_values  # noqa: E402
from orca_workspace_name import repository_label  # noqa: E402
from orca_placement_hook import NAME_SEPARATOR, branch_name, orca_arguments  # noqa: E402
from orca_terminal_records import (  # noqa: E402
    close_recorded as close_recorded, keep_mentioned_terminals, owned_record, record_terminal, response_text,
    result_record, unclosed_reason, unrecorded_reason, worktree_record,
)
from orca_status_transcript import (  # noqa: E402
    NOT_A_PROMPT as NOT_A_PROMPT, Turn, command_signals as command_signals, is_real_prompt as is_real_prompt, read_turns,
)
from required_checks_hook import segments_of  # noqa: E402

TICKET_KEY = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]+")
BRANCH_TICKET = re.compile(rf"(?<![A-Za-z0-9]){TICKET_KEY.pattern}(?![A-Za-z0-9])")
UNSAFE_IN_NAME = re.compile(r'["$`\\]')
READ_TIMEOUT_SECONDS = 3
STATE_SUBDIRECTORY = "orca-status"
FIRST_PROMPT = "upstream-workspace-name"
TAB_TITLE_LINE = (
    "Current Orca tab title: {title}. If this prompt asks about or for work the title does not name, such as another "
    "ticket, pull request, repository, document, or goal, retitle the tab before starting it. "
    "A follow-up, fix, review, merge, or question on the titled work keeps the title, as does one the user set."
)
TERMINAL_HANDLE_REFERENCES = frozenset({"$ORCA_TERMINAL_HANDLE", "${ORCA_TERMINAL_HANDLE}"})
ORCA_TERMINAL_MARKER = "ORCA_USER_DATA_PATH"


def inside(path: str, base: str) -> bool:
    base = os.path.normpath(base)
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def orca_run(*arguments: str, timeout: float = READ_TIMEOUT_SECONDS, env: dict | None = None) -> dict | None:
    """Run an `orca` command with `--json`; return its parsed result, or None when it failed or took too long."""
    try:
        result = subprocess.run(
            ["orca", *arguments, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            **({"env": env} if env is not None else {}),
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
    git_pre: dict = field(default_factory=dict)
    git_items: list[dict] = field(default_factory=list)
    git_stage: int = 0
    agents: list[dict] = field(default_factory=list)
    terminals: list[dict] = field(default_factory=list)
    spaces: list[dict] = field(default_factory=list)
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
        for name in ("creates", "agents", "terminals", "spaces", "git_items"):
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
        if isinstance(data.get("git_pre"), dict):
            state.git_pre = data["git_pre"]
        for name in ("seq", "shown_user", "shown_context", "git_stage"):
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
            "git_pre": self.git_pre,
            "git_items": self.git_items,
            "git_stage": self.git_stage,
            "agents": self.agents,
            "terminals": self.terminals,
            "spaces": self.spaces,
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


def literal_rename_titles(command: str) -> set[str]:
    """Return the literal titles requested for this session's own terminal."""
    handle = os.environ.get("ORCA_TERMINAL_HANDLE")
    found = set()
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
            found.add(title)
    return found


def confirmed_title(output: str, titles: set[str]) -> str | None:
    """Return the last successful rename of this tab matching a requested literal title."""
    handle = os.environ.get("ORCA_TERMINAL_HANDLE")
    if not handle or not titles:
        return None
    confirmed = None
    decoder = json.JSONDecoder()
    index = output.find("{")
    while index != -1:
        try:
            data, end = decoder.raw_decode(output, index)
        except ValueError:
            index = output.find("{", index + 1)
            continue
        result = data.get("result") if isinstance(data, dict) and data.get("ok") is True else None
        rename = result.get("rename") if isinstance(result, dict) else None
        if isinstance(rename, dict) and rename.get("handle") == handle and isinstance(rename.get("title"), str):
            title = " ".join(rename["title"].split())
            if title in titles:
                confirmed = title
        index = output.find("{", end)
    return confirmed


def record_title(command: str, state: State, output: str) -> None:
    title = confirmed_title(output, literal_rename_titles(command))
    if title is not None and title != state.tab_title:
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


def repository_path(worktree: dict, run: orca_terminal_cleanup.Run) -> str | None:
    repos = result_record(run("repo", "list"), "repos")
    if not isinstance(repos, list) or not worktree.get("repoId"):
        return None
    for repo in repos:
        if isinstance(repo, dict) and repo.get("id") == worktree["repoId"]:
            path = repo.get("path")
            return path if isinstance(path, str) else None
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
    repo = repository_path(worktree, run)
    if not repo:
        return None
    folder = repository_label(repo)
    if not folder:
        return None
    ticket = None
    if not default:
        original = os.path.basename(repo.rstrip("/"))
        suffix = next((name.removeprefix(label + NAME_SEPARATOR) for label in (original, folder)
                       if name.startswith(label + NAME_SEPARATOR)), None)
        if not suffix:
            return None
        ticket = TICKET_KEY.fullmatch(suffix)
    if not ticket and not worktree.get("isMainWorktree"):
        ticket = BRANCH_TICKET.search(branch)
    new_name = folder + NAME_SEPARATOR + (ticket[0] if ticket else branch)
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


def runs_in_herdr() -> bool:
    return bool(os.environ.get("HC_TERMINAL_ID")) and session_app.current() == "herdr"


def applies(event: object) -> bool:
    if not os.environ.get("ORCA_TERMINAL_HANDLE") and not os.environ.get("HC_TERMINAL_ID"):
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


def record_git(name: str, event: dict, state: State) -> bool:
    """Record a Git-only creation or stage end; return True when a successful stage-ending command was recorded."""
    command = orca_cleanup_state.git_command(event)
    cwd, use = event.get("cwd"), event.get("tool_use_id")
    if not command or not isinstance(cwd, str) or not os.path.isabs(cwd) or not isinstance(use, str):
        return False
    if name == "PreToolUse":
        snapshot = orca_cleanup_state.git_snapshot(command, cwd)
        if snapshot:
            state.git_pre[use] = snapshot
            state.git_pre = dict(list(state.git_pre.items())[-orca_cleanup_state.MAX_RECORDS:])
            state.save()
        return False
    snapshot = state.git_pre.pop(use, None)
    if not orca_cleanup_state.successful_git_tool(event, claude=language_guard.detect_host() == "claude"):
        if snapshot:
            state.save()
        return False
    if snapshot and snapshot["cwd"] == cwd and snapshot["command"] == command:
        item = orca_cleanup_state.confirm_git_creation(snapshot)
        if item:
            state.seq += 1
            state.git_items.append({**item, "seq": state.seq})
    stage = state.git_items and orca_cleanup_state.ends_stage(command)
    if stage:
        state.git_stage = state.seq
    if snapshot or stage:
        state.save()
    return bool(stage)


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


def json_objects(text: str) -> list[dict]:
    """Each JSON object that a command printed on a line of its own, or as its whole output."""
    found = []
    for part in [text, *text.splitlines()]:
        try:
            value = json.loads(part)
        except ValueError:
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


def cleanup_step(name: str, event: dict, state: State, stage_ended: bool = False,
                 herdr: bool = False) -> tuple[str | None, str | None]:
    """Start due worktree or shell cleanup and return the worktree notices for the user and the next prompt.

    A run also starts at once after a successful stage-ending Git command, without waiting for the turn to end.
    """
    close_terminals = name == "Stop" and any(not row.get("keep") for row in state.terminals)
    discover_idle = name == "Stop" and bool(event.get("session_id")) and not herdr
    if state.path is None or not (state.creates or state.git_items or discover_idle or close_terminals):
        return None, None
    cwd = event.get("cwd")
    if isinstance(cwd, str) and cwd != state.cwd:
        state.cwd = cwd
        state.save()
    results = orca_cleanup_state.read_results(orca_cleanup_state.result_path(state.path))
    items = state.creates + [item for item in state.git_items if item["seq"] <= state.git_stage]
    if (
        (name in ("Stop", "UserPromptSubmit") or stage_ended)
        and (herdr or os.environ.get(ORCA_TERMINAL_MARKER))
        and (discover_idle or close_terminals or orca_cleanup_state.needs_run(items, len(state.agents), results))
    ):
        orca_cleanup_state.start_run(state.path, close_terminals=close_terminals, discover_idle=discover_idle)
    user = orca_cleanup_state.unseen_notices(results, state.shown_user)
    context = orca_cleanup_state.unseen_notices(results, state.shown_context) if name == "UserPromptSubmit" else []
    if user:
        state.shown_user = max(item["seq"] for item in user)
    if context:
        state.shown_context = max(item["seq"] for item in context)
    if user or context:
        state.save()
    return (
        orca_cleanup_state.notice_line(user, herdr) if user else None,
        orca_cleanup_state.notice_line(context, herdr) if context else None,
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
    return stop_output(reason) if reason else None


def stop_output(reason: str) -> dict:
    if language_guard.detect_host() == "claude":
        return {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": reason}}
    return {"decision": "block", "reason": reason}


def first_prompt(state: State) -> str | None:
    handle = os.environ.get("ORCA_TERMINAL_HANDLE")
    if not handle or state.path is None or FIRST_PROMPT in state.fired:
        return None
    migrated = "unused-terminals" in state.fired
    if migrated:
        state.checked_workspace = None
    if not state.mark(FIRST_PROMPT):
        return None
    listing = []

    def run(*arguments: str, timeout: float = READ_TIMEOUT_SECONDS) -> dict | None:
        if arguments != ("terminal", "list"):
            return orca_run(*arguments, timeout=timeout)
        if not listing:
            listing.append(orca_run(*arguments, timeout=timeout))
        return listing[0]

    if not migrated:
        orca_terminal_cleanup.close_unused(run, handle)
    naming = naming_runner()
    return check_current_name(state, naming, terminals=lambda: run("terminal", "list"))


def handle(event: object) -> dict | None:
    if isinstance(event, dict) and event.get("hook_event_name") == "PostToolUse":
        tool = event.get("tool_input")
        command = tool.get("command") if isinstance(tool, dict) else None
        if isinstance(command, str) and all(word in command for word in ("orca", "orchestration", "send")):
            import orca_held_mail

            if send := orca_held_mail.held_send(event):
                path = status_path(event.get("session_id"))
                if path is None:
                    return orca_held_mail.response(event, send, State(None))
                with orca_cleanup_state.status_lock(path):
                    return orca_held_mail.response(event, send, State.read(path))
    if not applies(event):
        return None
    name = event.get("hook_event_name")
    if name not in ("Stop", "PreToolUse", "PostToolUse", "UserPromptSubmit"):
        return None
    handler = handle_event
    if runs_in_herdr():
        import herdr_status

        handler = herdr_status.handle_event
    path = status_path(event.get("session_id"))
    if path is None:
        return handler(name, event, State(None))
    with orca_cleanup_state.status_lock(path):
        return handler(name, event, State.read(path))


def handle_event(name: str, event: dict, state: State) -> dict | None:
    command = None
    stage_ended = False
    if name == "PreToolUse":
        if os.environ.get(ORCA_TERMINAL_MARKER):
            record_git(name, event, state)
        return None
    if name == "Stop":
        keep_mentioned_terminals(event, state)
        output = handle_stop(event, state)
    elif name == "PostToolUse":
        stage_ended = bool(os.environ.get(ORCA_TERMINAL_MARKER)) and record_git(name, event, state)
        record_terminal(event, state, naming_runner)
        record_own_rename(event, state)
        command = name_created_worktree(event, state, record_creations(event, state))
        output = None
    else:
        command = first_prompt(state)
        output = title_context(state)
    user, context = cleanup_step(name, event, state, stage_ended)
    notice = f"This workspace needs a name for its current branch. Run {command}." if command else None
    return with_notices(output, name, user, "\n".join(filter(None, [notice, context])))


def stopped(verb: str, reason: str) -> int:
    """Print the check that kept `verb` from doing what it was asked, in one line, and return the failure status."""
    print(f"{verb} did nothing: {reason}", file=sys.stderr)
    return 1


def terminal_action(verb: str, target: str) -> int:
    from approval_state_grants import parent_link

    session = parent_link(os.environ)
    if not session:
        return stopped(verb, "this shell has no session link, so no terminal record can be matched to a session")
    if not applies({}):
        return stopped(verb, "the worktree status hook is not active in this environment")
    path = status_path(session.partition(":")[2])
    if path is None:
        return stopped(verb, "the session has no status file")
    with orca_cleanup_state.status_lock(path):
        state = State.read(path)
        first = verb == "close-first"
        if runs_in_herdr():
            import herdr_status

            reason = herdr_status.terminal_action(verb, target, state)
            return 0 if reason is None else stopped(verb, reason)
        record = owned_record(state, target, first)
        if record is None:
            if first:
                return stopped(verb, unrecorded_reason(naming_runner(), target, target))
            return stopped(verb, f"this session recorded no terminal {target} from a fresh creation")
        if verb == "keep-terminal":
            record["keep"] = True
            return 0 if state.save() else stopped(verb, "the record could not be saved")
        reason = unclosed_reason(state, record, naming_runner(), first)
        return 0 if reason is None else stopped(verb, reason)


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
