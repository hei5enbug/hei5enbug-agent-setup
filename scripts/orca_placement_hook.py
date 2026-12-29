"""PreToolUse hook: deny a command that creates a top-level Orca worktree or starts an agent session on low memory.

It denies `orca worktree create` with `--no-parent` and `orca orchestration worker-start` with `--worktree
new-top-level`, also inside a command substitution; a here-document body is checked only for command
substitutions, since Bash never runs it as a command. It also denies a local agent session start through Orca
when the available memory is below the `session_memory_min_mb` option.

It denies a worktree whose parent belongs to another repository than the worktree itself, from `orca worktree create`,
a `worker-start` that creates a worktree, or `orca worktree set --parent-worktree`, when both repositories can be
resolved; a `folder:<id>` parent, an Orca folder workspace, belongs to no repository and is allowed. It also denies `orca worktree set --workspace-status completed` for a worktree with uncommitted changes or commits
its upstream lacks, and, inside an Orca terminal, an `EnterWorktree` call that would create a worktree Orca never
lists. It denies `orca worktree set --display-name <name>` on a worktree that `orca worktree list` marks
`isMainWorktree: true` unless the name is empty or exactly `<repository folder> · <current branch>`, resolving `path:`,
`id:`, `name:`, `branch:`, and `identity:` selectors through the list and `active` or `current` through
`orca worktree current` in the event's directory. An unreadable Orca, an unlisted target, or a selector that matches both a main clone and
another worktree lets the command pass. The input is parsed only when its raw text contains orca and a word one of
those rules needs, or EnterWorktree.

It denies an `orca worktree create` for this machine that shows no need for a workspace (`--agent`, a
`HEI5ENBUG_WORKSPACE_FOR=session` or `user` prefix, or another host) with the equivalent `git worktree add`, and, in an
Orca terminal, a `git worktree add` or `orca worktree create` that `worktree_creation_form.py` calls unrecordable, or
whose destination path exists. That module also decides the form for the cleanup recorder.

A session start that names no model, or names Fable or Astra while the user's latest prompt does not name that
model, is denied with the model and effort to use by role; `orca_session_model.py` holds that rule.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass

import hook_runtime
import orca_placement_memory
import orca_reuse_guard
import orca_session_model
from herdr_core import in_terminal
from orca_workspace_name import repository_label
from herdr_command import names_herdr
from required_checks_hook import ASSIGNMENT, WRAPPERS, command_of, segments_of
from worktree_creation_form import (  # noqa: F401  (orca_arguments is imported from here by other hooks)
    git_worktree_add as recordable_git_add, is_worktree_create, orca_arguments, standalone_orca_create, workspace_need,
)

HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
MAX_TEXTS = 64
AGENT_PROGRAMS = frozenset({"claude", "codex"})
PREFILTER_WORDS = (
    "no-parent", "new-top-level", "--agent", "worker-start", "--command", "completed", "parent-worktree",
    "display-name", "create",
)
NAME_SEPARATOR = " \u00b7 "
GIT_TIMEOUT_SECONDS = 2
ORCA_TIMEOUT_SECONDS = 2
MAX_LISTED_FILES = 5
REASON = (
    "Blocked: this command creates a top-level Orca worktree. Put a new worktree under its own repository's "
    "existing workspace: use `--parent-worktree active` in this repository, "
    "or `--parent-worktree id:<repoId>::<clone path>` for another repository's workspace; with orchestration, use "
    "`--worktree new-child` or an existing worktree. Only when Orca lists no workspace for the repository, or the "
    "user asked for a top-level worktree in "
    "this conversation, create it with a parent and then run `orca worktree set --worktree <id> --no-parent "
    "--json`."
)
MEMORY_REASON = (
    "Blocked: {available} MB of memory is available, below the {threshold} MB this plugin keeps free before "
    "starting another agent session. " + orca_placement_memory.BLOCKED_TASK_GUIDANCE
)
PARENT_REASON = (
    "Blocked: this worktree's parent belongs to another repository. Every worktree goes under its own repository's "
    "workspace, `--parent-worktree id:<repoId>::<clone path>`, or `active` only when the current worktree is that "
    "workspace, or under the Orca folder workspace the user named for the ticket, `--parent-worktree folder:<id>`, "
    "also in a task that changes several repositories. Tie a ticket's worktrees in several repositories by "
    "`--reference <issue link>`, a display name `<repository folder> · <ticket key>`, and one orchestration Run, as "
    "`instructions/orca-groups.md` says."
)
ENTER_REASON = (
    "Blocked: a worktree made with EnterWorktree is one the hooks never record, so the cleanup never finds it. "
    "Create it alone, with literal values: `git -C <repo> worktree add <path outside every checkout> -b <branch> "
    "<base>`, then work in that path. Use `orca worktree create ... --agent <host> --model <id> --effort <level> "
    "--json` instead only when an agent session will run there in Orca; in Herdr, start it in that path. To continue in an existing worktree, call "
    "EnterWorktree with its `path`."
)
MAIN_CLONE_REASON = (
    "Blocked: this worktree is the repository's main clone, which other sessions share, so its display name can "
    "only be {allowed}. Label this session with `orca terminal rename "
    "--terminal \"$ORCA_TERMINAL_HANDLE\" --title \"<ticket key> <short summary>\" --json` instead."
)
GIT_FORM_REASON = (
    "Blocked: the hooks record a worktree only from one literal creation command, and this form they cannot record, "
    "so the cleanup would never find the worktree. Run the creation alone with literal values, as `git [-C <repo>] "
    "worktree add <path> [-b <branch>] [<commit>]`: no `cd`, `&&`, `;`, pipe, redirect, variable, or substitution "
    "before, after, or inside it, and an option only from `git worktree add`'s own list."
)
ORCA_FORM_REASON = (
    "Blocked: the hooks record a workspace and its first terminal only from one literal creation command, and this "
    "form they cannot record, so the cleanup would never find them. Run `orca worktree create ... --json` alone with "
    "literal values: no `cd`, `&&`, `;`, pipe such as `| jq`, redirect, variable, or substitution before, after, or "
    "inside it. Read the result from its own output."
)
PATH_EXISTS_REASON = (
    "Blocked: `{path}` already exists, even if it is an empty folder, so the hooks cannot show that this command "
    "created it and would never remove it. Run the command with a path that does not exist."
)
NO_WORKSPACE_REASON = (
    "Blocked: this `orca worktree create` adds an Orca workspace with a blank first tab, and nothing shows that an "
    "agent session will run there. For a worktree that only this session, its native subagents, or scripts that open "
    "no Orca terminal work in, create it with Git, alone and with literal values: `{command}`. Create the workspace "
    "only when it holds a session: add `--agent <host> --model <id> --effort <level>`, or prefix the same command with "
    "`HEI5ENBUG_WORKSPACE_FOR=session` when an agent session starts there in a later step, or with "
    "`HEI5ENBUG_WORKSPACE_FOR=user` when the user asked for the workspace. A command for another host passes as it is."
)
GIT_OPTIONS_WITH_VALUE = frozenset({"-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"})
COMPLETED_REASON = (
    "Blocked: this worktree is not done, so it cannot be marked completed: {remaining}. Commit and push the work, "
    "or keep the status unchanged; set `completed` only when no change of the task is left."
)


def creates_top_level_worktree(tokens: list[str]) -> bool:
    arguments = orca_arguments(tokens)
    if arguments is None:
        return False
    pair = [token for token in arguments if not token.startswith("-")][:2]
    if pair == ["worktree", "create"]:
        return "--no-parent" in arguments
    if pair == ["orchestration", "worker-start"]:
        if "--worktree=new-top-level" in arguments:
            return True
        return any(
            token == "--worktree" and following == "new-top-level"
            for token, following in zip(arguments, arguments[1:])
        )
    return False


def option_after(arguments: list[str], name: str) -> str | None:
    """Return the value of `--name value` or `--name=value`, or None when it is absent or has no value."""
    for token, following in zip(arguments, [*arguments[1:], None]):
        if token == name and following is not None:
            return following
        if token.startswith(name + "=") and len(token) > len(name) + 1:
            return token[len(name) + 1 :]
    return None


def agent_command_model(words: list[str]) -> str | None:
    """Return the model a `claude` or `codex` command line names with `--model`, `-m`, or `-c model=`, or None."""
    model = option_after(words, "--model") or option_after(words, "-m")
    if model is not None:
        return model
    for flag, value in zip(words, words[1:]):
        if flag in ("-c", "--config") and value.startswith("model="):
            return value[len("model=") :].strip("\"'") or None
    return None


def started_models(arguments: list[str], pair: list[str]) -> list[str | None]:
    """Return the model each agent session this command starts names, None for a session that names none."""
    for token in arguments:
        if token == "--" or token.startswith("#"):
            break
        if token in {"--help", "-h"}:
            return []
    if pair in (["orchestration", "worker-start"], ["agent", "launch"]) or (
        pair == ["worktree", "create"] and option_after(arguments, "--agent") is not None
    ):
        return [option_after(arguments, "--model")]
    if pair == ["terminal", "create"]:
        command = option_after(arguments, "--command") or ""
    elif pair == ["terminal", "send"] and "--enter" in arguments:
        command = option_after(arguments, "--text") or ""
    else:
        return []
    return [agent_command_model(words) for words in segments_of(command) if runs_agent_program(words)]


def agent_index(tokens: list[str]) -> int | None:
    """Where a command line names the `claude` or `codex` it runs, or None when it runs neither."""
    index = 0
    while index < len(tokens) and (ASSIGNMENT.match(tokens[index]) or tokens[index] in WRAPPERS):
        index += 1
    return index if index < len(tokens) and os.path.basename(tokens[index]) in AGENT_PROGRAMS else None


def runs_agent_program(tokens: list[str]) -> bool:
    return agent_index(tokens) is not None


def in_app_terminal() -> bool:
    return bool(os.environ.get("ORCA_TERMINAL_HANDLE")) or in_terminal()


def routing_value(arguments: list[str], name: str) -> str:
    """Return a literal Orca routing argument using the last occurrence of its flag."""
    for index in range(len(arguments) - 1, -1, -1):
        key, equals, value = arguments[index].partition("=")
        if key != name:
            continue
        if not equals:
            value = arguments[index + 1] if index + 1 < len(arguments) else ""
        value = value.strip()
        if len(value) > 1 and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1].strip()
        return "" if value.startswith("-") or "$" in value or "`" in value else value
    return ""


def terminal_send_target(arguments: list[str]) -> dict:
    """Read the terminal record for a send with a literal handle."""
    handle = routing_value(arguments, "--terminal")
    if not handle or any(token.partition("=")[0] == "--pairing-code" for token in arguments):
        return {}
    command = ["orca", "terminal", "show", "--terminal", handle, "--json"]
    if environment := routing_value(arguments, "--environment"):
        command.extend(["--environment", environment])
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=hook_runtime.call_timeout(ORCA_TIMEOUT_SECONDS), check=False)
        payload = json.loads(result.stdout)
        if payload.get("ok") is False:
            return {}
        terminal = payload["result"]["terminal"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    if result.returncode == 0 and isinstance(terminal, dict) and terminal.get("handle") == handle:
        return terminal
    return {}


def remote_execution_host(host: object) -> bool:
    if not isinstance(host, str):
        return False
    kind, _, identifier = host.partition(":")
    return bool(identifier and kind in {"ssh", "runtime"} and host != "runtime:unresolved-owner")


def launch_target(arguments: list[str], execution_host: object = None) -> tuple[str, str]:
    """Return the kind and value of the machine that will run the session."""
    comment = next((index for index, token in enumerate(arguments) if token.startswith("#")), len(arguments))
    arguments = arguments[:comment]
    for flag in ("--on", "--environment"):
        value = routing_value(arguments, flag)
        if value and value.casefold() != "local":
            return "environment", value
    host = routing_value(arguments, "--host")
    workspace = routing_value(arguments, "--worktree")
    if not host and workspace.startswith("identity:"):
        owner, separator, worktree = workspace.removeprefix("identity:").partition("|")
        if separator and worktree:
            host = owner
    if not remote_execution_host(host) and remote_execution_host(execution_host):
        host = execution_host
    if remote_execution_host(host):
        kind, _, value = host.partition(":")
        return kind, value
    if host and host.casefold() not in {"local", "this machine", "runtime:unresolved-owner"}:
        return "ssh", host
    return "local", ""


def remote_launch(arguments: list[str]) -> bool:
    """Identify a different execution machine from the command's explicit routing information."""
    return launch_target(arguments)[0] != "local"


def session_launches(segments: list[list[str]]) -> list[tuple[tuple[str, str], list[str | None]]]:
    launches = []
    for tokens in segments:
        arguments = orca_arguments(tokens) or []
        pair = [token for token in arguments if not token.startswith("-")][:2]
        models = started_models(arguments, pair)
        if not models:
            continue
        target = terminal_send_target(arguments) if pair == ["terminal", "send"] else {}
        if target.get("agentIdentity"):
            continue
        launches.append((launch_target(arguments, target.get("executionHostId")), models))
    return launches


@dataclass
class RepoRef:
    """What a selector says about a repository: its Orca id and a path inside it, or the current worktree."""

    id: str | None = None
    path: str | None = None
    current: bool = False


def repo_ref(selector: str | None, cwd: str, worktree: bool) -> RepoRef | None:
    """Resolve a `--repo`, `--worktree`, or `--parent-worktree` selector; None when it names no known repository."""
    if selector is None or selector in ("active", "current"):
        return RepoRef(path=cwd, current=True)
    if selector.startswith("id:"):
        value = selector[3:]
        if "::" in value:
            repo_id, path = value.split("::", 1)
            return RepoRef(id=repo_id or None, path=path or None)
        return None if worktree or not value else RepoRef(id=value)
    if selector.startswith("path:") and len(selector) > 5:
        return RepoRef(path=selector[5:])
    return None


def git_common_dir(path: str) -> str | None:
    output = git_output(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return os.path.realpath(output.strip()) if output and output.strip() else None


def current_repo_id() -> str | None:
    try:
        result = subprocess.run(
            ["orca", "worktree", "current", "--json"],
            capture_output=True, text=True, timeout=hook_runtime.call_timeout(GIT_TIMEOUT_SECONDS), check=False,
        )
        value = json.loads(result.stdout)["result"]["worktree"]["repoId"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None
    return value if result.returncode == 0 and isinstance(value, str) and value else None


def same_repository(first: RepoRef, second: RepoRef) -> bool | None:
    """Return whether two references name one repository, or None when that cannot be decided."""
    for left, right in ((first, second), (second, first)):
        if left.current and left.id is None and right.id is not None:
            left.id = current_repo_id()
    if first.id is not None and second.id is not None:
        return first.id == second.id
    if first.path is not None and second.path is not None:
        directories = (git_common_dir(first.path), git_common_dir(second.path))
        return directories[0] == directories[1] if all(directories) else None
    return None


def parent_denial(tokens: list[str], cwd: str) -> bool:
    """Report whether a command gives a worktree a parent that belongs to another repository."""
    arguments = orca_arguments(tokens)
    if arguments is None or "--no-parent" in arguments:
        return False
    pair = [token for token in arguments if not token.startswith("-")][:2]
    parent = option_after(arguments, "--parent-worktree")
    if parent is not None and parent.startswith("folder:"):
        return False
    if pair == ["worktree", "create"]:
        repo = option_after(arguments, "--repo")
        project = option_after(arguments, "--project") or option_after(arguments, "--project-host-setup")
        if repo is None and project and remote_launch(tokens):
            return False
        target = repo_ref(repo, cwd, worktree=False)
    elif pair == ["worktree", "set"]:
        target = repo_ref(option_after(arguments, "--worktree"), cwd, worktree=True)
    elif pair == ["orchestration", "worker-start"] and option_after(arguments, "--worktree") == "new-child":
        target, parent = repo_ref(option_after(arguments, "--repo"), cwd, worktree=False), "current"
    else:
        return False
    parent_ref = repo_ref(parent, cwd, worktree=True) if parent is not None else None
    if target is None or parent_ref is None:
        return False
    return same_repository(target, parent_ref) is False


def worktree_path(arguments: list[str], cwd: str) -> str | None:
    """Return the path a `--worktree` selector names, the current directory for the current worktree, or None."""
    selector = option_after(arguments, "--worktree")
    if selector is None or selector in ("active", "current"):
        return cwd
    if selector.startswith("id:") and "::" in selector:
        return selector.split("::", 1)[1] or None
    if selector.startswith("path:"):
        return selector[len("path:") :] or None
    return None


def git_output(path: str, *arguments: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", path, "--no-optional-locks", *arguments],
            capture_output=True,
            text=True,
            timeout=hook_runtime.call_timeout(GIT_TIMEOUT_SECONDS),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def remaining_work(path: str) -> str | None:
    """Describe the uncommitted changes and unpushed commits of the worktree at `path`; None when none or unreadable."""
    status = git_output(path, "status", "--porcelain")
    if status is None:
        return None
    parts = []
    changes = [line[3:] for line in status.splitlines() if line.strip()]
    if changes:
        listed = ", ".join(changes[:MAX_LISTED_FILES])
        more = f", and {len(changes) - MAX_LISTED_FILES} more" if len(changes) > MAX_LISTED_FILES else ""
        parts.append(f"{len(changes)} uncommitted change{'s' if len(changes) != 1 else ''} ({listed}{more})")
    ahead = git_output(path, "rev-list", "--count", "@{upstream}..HEAD")
    if ahead is None:
        ahead = git_output(path, "rev-list", "--count", "HEAD", "--not", "--remotes")
    if ahead is not None and ahead.strip().isdigit() and int(ahead) > 0:
        count = int(ahead)
        parts.append(f"{count} commit{'s' if count != 1 else ''} its upstream lacks")
    return "; ".join(parts) or None


def completed_denial(tokens: list[str], cwd: str) -> str | None:
    arguments = orca_arguments(tokens)
    if arguments is None:
        return None
    if [token for token in arguments if not token.startswith("-")][:2] != ["worktree", "set"]:
        return None
    if option_after(arguments, "--workspace-status") != "completed":
        return None
    path = worktree_path(arguments, cwd)
    remaining = remaining_work(path) if path and os.path.isdir(path) else None
    return COMPLETED_REASON.format(remaining=remaining) if remaining else None


def orca_result(cwd: str, *arguments: str) -> dict | None:
    """Return the `result` of an `orca ... --json` command run in `cwd`, or None when it failed."""
    try:
        run = subprocess.run(
            ["orca", *arguments, "--json"], capture_output=True, text=True,
            timeout=hook_runtime.call_timeout(ORCA_TIMEOUT_SECONDS), check=False,
            cwd=cwd if os.path.isdir(cwd) else None,
        )
        payload = json.loads(run.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    result = payload.get("result") if isinstance(payload, dict) and run.returncode == 0 and payload.get("ok") is not False else None
    return result if isinstance(result, dict) else None


def branch_name(value: object) -> str:
    return value.removeprefix("refs/heads/") if isinstance(value, str) else ""


def same_path(first: object, second: object) -> bool:
    if not (isinstance(first, str) and isinstance(second, str) and first and second):
        return False
    return os.path.realpath(first) == os.path.realpath(second)


def selects(record: dict, selector: str) -> bool:
    """Report whether a listed worktree record is the one an explicit selector names."""
    kind, _, value = selector.partition(":")
    if not value:
        return False
    if kind == "path":
        return same_path(record.get("path"), value)
    if kind == "id":
        repo_id, _, path = value.partition("::")
        return record.get("id") == value or (
            bool(path) and record.get("repoId") == repo_id and same_path(record.get("path"), path)
        )
    if kind == "name":
        return record.get("displayName") == value
    if kind == "branch":
        return branch_name(record.get("branch")) == branch_name(value)
    if kind == "identity":
        identity = record.get("identity")
        return (identity.get("key") if isinstance(identity, dict) else identity) == value
    return False


def main_clone_records(selector: str, cwd: str) -> list[dict]:
    """Return the worktree records a selector names when Orca lists them and every one is a repository's main clone."""
    if selector in ("active", "current"):
        result = orca_result(cwd, "worktree", "current")
        record = result.get("worktree") if result else None
        return [record] if isinstance(record, dict) and record.get("isMainWorktree") is True else []
    result = orca_result(cwd, "worktree", "list")
    records = result.get("worktrees") if result else None
    if not isinstance(records, list):
        return []
    matches = [record for record in records if isinstance(record, dict) and selects(record, selector)]
    return matches if all(record.get("isMainWorktree") is True for record in matches) else []


def allowed_main_clone_name(record: dict) -> str | None:
    """Return `<repository folder> · <current branch>` of a main clone, or None when it has no branch or path."""
    path, branch = record.get("path"), branch_name(record.get("branch"))
    folder = repository_label(path) if isinstance(path, str) and branch else ""
    return f"{folder}{NAME_SEPARATOR}{branch}" if folder and branch else None


def main_clone_rename_denial(tokens: list[str], cwd: str) -> str | None:
    """Return the denial for a command that gives a repository's main clone a name other than its allowed one."""
    arguments = orca_arguments(tokens)
    if arguments is None or [token for token in arguments if not token.startswith("-")][:2] != ["worktree", "set"]:
        return None
    name = option_after(arguments, "--display-name")
    selector = option_after(arguments, "--worktree")
    if not (name and name.strip() and selector):
        return None
    records = main_clone_records(selector, cwd)
    if not records:
        return None
    allowed = [allowed_main_clone_name(record) for record in records]
    if all(value is not None and name.strip() == value for value in allowed):
        return None
    first = next((value for value in allowed if value), None)
    allowed_text = f"`{first}` or empty" if first else "empty"
    return MAIN_CLONE_REASON.format(allowed=f"{allowed_text}, which restores the automatic name")


def creates_worktree_through_host(raw: str) -> bool:
    """Report whether `raw` is an EnterWorktree call, inside an Orca or Herdr terminal, that creates a worktree."""
    if not in_app_terminal():
        return False
    try:
        event = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(event, dict) or event.get("tool_name") != "EnterWorktree":
        return False
    tool_input = event.get("tool_input")
    path = tool_input.get("path") if isinstance(tool_input, dict) else None
    return not (isinstance(path, str) and path.strip())


def git_worktree_add(tokens: list[str], cwd: str) -> tuple[str, list[str]] | None:
    """Return the repository and the arguments after `worktree add` of a `git` command, or None for any other command."""
    index = 0
    while index < len(tokens) and (ASSIGNMENT.match(tokens[index]) or tokens[index] in WRAPPERS):
        index += 1
    if index >= len(tokens) or os.path.basename(tokens[index]) != "git":
        return None
    repository, index = cwd, index + 1
    while index < len(tokens) and tokens[index].startswith("-"):
        if tokens[index] == "-C" and index + 1 < len(tokens):
            repository = os.path.normpath(os.path.join(repository, tokens[index + 1]))
        index += 2 if tokens[index] == "-C" or tokens[index] in GIT_OPTIONS_WITH_VALUE else 1
    if tokens[index : index + 2] != ["worktree", "add"]:
        return None
    return repository, tokens[index + 2 :]


def is_help(arguments: list[str]) -> bool:
    return "--help" in arguments or "-h" in arguments


def git_add_denial(command: str, cwd: str) -> str | None:
    """Return the denial for a `git worktree add` the hooks cannot record, or whose destination path already exists."""
    adds = (git_worktree_add(tokens, cwd) for text in texts_to_check(command) for tokens in segments_of(text))
    if not any(parsed is not None and not is_help(parsed[1]) for parsed in adds):
        return None
    recordable = recordable_git_add(command, cwd)
    if recordable is None:
        return GIT_FORM_REASON
    if os.path.lexists(recordable["path"]):
        return PATH_EXISTS_REASON.format(path=recordable["path"])
    return None


def repository_path(selector: str) -> str | None:
    if selector.startswith("path:"):
        return selector[len("path:") :] or None
    if selector.startswith("id:") and "::" in selector:
        return selector.split("::", 1)[1] or None
    return None


def git_equivalent(arguments: list[str]) -> str:
    """Return the `git worktree add` command that makes the worktree an `orca worktree create` command names."""
    clone = repository_path(routing_value(arguments, "--repo"))
    name = routing_value(arguments, "--name")
    branch = routing_value(arguments, "--branch") or name
    base = routing_value(arguments, "--base-branch")
    path = "<path outside every checkout>"
    if clone and name:
        path = shlex.quote(f"{clone.rstrip('/')}-{name.replace('/', '-')}")
    command = ["git", "-C", shlex.quote(clone) if clone else "<clone path>", "worktree", "add", path,
               "-b", shlex.quote(branch) if branch else "<branch>"]
    return " ".join([*command, shlex.quote(base)] if base else command)


def shows_workspace_need(tokens: list[str], arguments: list[str]) -> bool:
    """Report whether an `orca worktree create` shows an agent session, a user request, or another host."""
    return (
        option_after(arguments, "--agent") is not None
        or workspace_need(tokens) is not None
        or launch_target(arguments)[0] != "local"
        or any(token.partition("=")[0] == "--pairing-code" for token in arguments)
        or (any(token.partition("=")[0] in ("--project", "--project-host-setup") for token in arguments)
            and not routing_value(arguments, "--host"))
        or any(token.partition("=")[0] in ("--retry-request", "--retry-launch") for token in arguments)
    )


def orca_create_denial(segments: list[list[str]], command: str) -> str | None:
    """Return the denial for an `orca worktree create` that shows no need for a workspace, or that cannot be recorded."""
    creates = [(tokens, arguments) for tokens in segments if (arguments := orca_arguments(tokens)) is not None
               and is_worktree_create(arguments) and not is_help(arguments)]
    for tokens, arguments in creates:
        if not shows_workspace_need(tokens, arguments):
            return NO_WORKSPACE_REASON.format(command=git_equivalent(arguments))
    if creates and os.environ.get("ORCA_TERMINAL_HANDLE") and standalone_orca_create(command) is None:
        return ORCA_FORM_REASON
    return None


def split_heredocs(text: str) -> tuple[str, list[str]]:
    """Return the text without here-document bodies, and the bodies whose delimiter is unquoted."""
    kept: list[str] = []
    expanded: list[str] = []
    pending: list[tuple[str, bool, bool]] = []
    body: list[str] = []
    for line in text.split("\n"):
        if pending:
            delimiter, strip_tabs, unquoted = pending[0]
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                pending.pop(0)
                if unquoted:
                    expanded.append("\n".join(body))
                body = []
            else:
                body.append(line)
            continue
        kept.append(line)
        pending = [(match[3], match[1] == "-", not match[2]) for match in HEREDOC.finditer(line)]
    if pending and pending[0][2]:
        expanded.append("\n".join(body))
    return "\n".join(kept), expanded


def substitutions(text: str, shell_quotes: bool = True) -> list[str]:
    """Return the contents of each outermost `$(...)` and backtick command substitution.

    With shell quoting, an escaped `$` or backtick and text inside single quotes stay literal; a here-document body
    has no such quoting, so it is scanned with `shell_quotes` off.
    """
    found: list[str] = []
    index = 0
    in_double = False
    while index < len(text):
        char = text[index]
        if shell_quotes and char == "\\":
            index += 2
        elif shell_quotes and char == "'" and not in_double:
            end = text.find("'", index + 1)
            index = len(text) if end < 0 else end + 1
        elif shell_quotes and char == '"':
            in_double = not in_double
            index += 1
        elif text.startswith("$(", index) and not text.startswith("$((", index):
            depth, end = 1, index + 2
            while end < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                end += 1
            found.append(text[index + 2 : end - 1] if depth == 0 else text[index + 2 :])
            index = end
        elif text[index] == "`":
            end = text.find("`", index + 1)
            found.append(text[index + 1 :] if end < 0 else text[index + 1 : end])
            index = len(text) if end < 0 else end + 1
        else:
            index += 1
    return found


def texts_to_check(command: str) -> list[str]:
    pending = [command]
    checked: list[str] = []
    while pending and len(checked) < MAX_TEXTS:
        kept, bodies = split_heredocs(pending.pop())
        checked.append(kept)
        pending.extend(substitutions(kept))
        for body in bodies:
            pending.extend(substitutions(body, shell_quotes=False))
    return checked


def event_of(raw: str) -> dict:
    try:
        event = json.loads(raw)
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def event_cwd(raw: str) -> str:
    try:
        value = json.loads(raw).get("cwd")
    except (ValueError, AttributeError):
        value = None
    return value if isinstance(value, str) and value else os.getcwd()


def deny(reason: str) -> None:
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    print(json.dumps(output, ensure_ascii=False))


def main() -> int:
    raw = sys.stdin.read()
    if "EnterWorktree" in raw and creates_worktree_through_host(raw):
        deny(ENTER_REASON)
        return 0
    if "worktree" in raw and "add" in raw and in_app_terminal():
        command = command_of(raw)
        reason = command and git_add_denial(command, event_cwd(raw))
        if reason:
            deny(reason)
            return 0
    if names_herdr(raw):
        import herdr_placement

        command = command_of(raw)
        reason = command and herdr_placement.denial(command, event_of(raw), MEMORY_REASON)
        if reason:
            deny(reason)
            return 0
    if "orca" not in raw or not (
        any(word in raw for word in PREFILTER_WORDS) or ("agent" in raw and "launch" in raw)
        or ("terminal" in raw and "send" in raw and "--enter" in raw)
    ):
        return 0
    command = command_of(raw)
    if command is None:
        return 0
    segments = [tokens for text in texts_to_check(command) for tokens in segments_of(text)]
    cwd = event_cwd(raw)
    if any(creates_top_level_worktree(tokens) for tokens in segments):
        deny(REASON)
        return 0
    if any(parent_denial(tokens, cwd) for tokens in segments):
        deny(PARENT_REASON)
        return 0
    if reason := orca_create_denial(segments, command):
        deny(reason)
        return 0
    pairs = [(arguments, runs_agent_program(tokens)) for tokens in segments
             if (arguments := orca_arguments(tokens)) is not None and not is_help(arguments)]
    if reason := orca_reuse_guard.reuse_denial(
        pairs, raw, cwd, lambda *arguments, **_: {"result": orca_result(cwd, *arguments)}, git_common_dir, repository_path,
    ):
        deny(reason)
        return 0
    launches = session_launches(segments)
    reason = orca_placement_memory.memory_reason([target for target, _ in launches], MEMORY_REASON) if launches else None
    if reason is None:
        reason = next((r for r in (completed_denial(tokens, cwd) for tokens in segments) if r), None)
    if reason is None:
        reason = next((r for r in (main_clone_rename_denial(tokens, cwd) for tokens in segments) if r), None)
    if reason is None:
        reason = orca_session_model.denial([model for _, models in launches for model in models], event_of(raw))
    if reason:
        deny(reason)
    return 0


if __name__ == "__main__":
    sys.exit(hook_runtime.run("orca_placement_hook.py", main))
