"""Capture cleanup ownership and manage detached runs, rechecks, and notices for the Orca status hook."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import worktree_creation_form
from git_content_check import GitError, Repository
from orca_placement_hook import orca_arguments
from required_checks_hook import git_subcommand, segments_of

HOST_PROGRAMS = frozenset({"claude", "codex", "opencode", "gemini"})
NEW_WORKTREES = frozenset({"new-child", "new-top-level"})
OWN_WORKTREES = frozenset({"current", "active"})
SLACK_SECONDS = 2.0
FALLBACK_WINDOW_SECONDS = 120.0
MAX_RECORDS = 50
DEFAULT_RUN_SECONDS = 120.0
LOCK_GRACE_SECONDS = 30.0
CLAIM_SECONDS = 30
RUN_SCRIPT = Path(__file__).with_name("orca_cleanup_run.py")
DONE_STATES = frozenset({"removed", "none", "gone"})
RECHECK_SECONDS = 30 * 60
ANALYSIS_SECONDS = RECHECK_SECONDS
GIT_FAILURE = re.compile(r"(?m)^(?:fatal|error): ")
STAGE_COMMANDS = frozenset({"merge", "push", "rebase", "cherry-pick", "pull"})


def git_command(event: dict) -> str:
    value = event.get("tool_input")
    command = value.get("command") if isinstance(value, dict) else None
    return command if event.get("tool_name") == "Bash" and isinstance(command, str) else ""


def ends_stage(command: str) -> bool:
    return any(git_subcommand(tokens) in STAGE_COMMANDS or tokens[:3] == ["gh", "pr", "merge"]
               for tokens in segments_of(command))


def git_creation(command: str, cwd: str) -> dict | None:
    """Identify literal, single Git commands whose output can prove creation."""
    added = worktree_creation_form.git_worktree_add(command, cwd)
    if added is not None:
        return added
    if not command or re.search(r"[$`;&|<>\n\r*?\[\]{}~]", command):
        return None
    try:
        git, *args = shlex.split(command)
    except ValueError:
        return None
    if git != "git":
        return None
    if len(args) >= 2 and args[0] == "-C":
        cwd = os.path.join(cwd, args[1])
        args = args[2:]
    branch = None
    if len(args) in (2, 3) and args[:1] == ["branch"]:
        if any(value.startswith("-") for value in args[1:]):
            return None
        branch = args[1]
    elif len(args) in (3, 4) and args[:2] in (["switch", "-c"], ["checkout", "-b"]):
        branch = args[2]
    else:
        return None
    if branch and (branch.startswith("-") or not branch.strip()):
        return None
    return {"cwd": os.path.realpath(cwd), "path": None, "branch": branch}


def git_identity(path: str) -> list[int]:
    stat = os.stat(path, follow_symlinks=False)
    return [stat.st_dev, stat.st_ino]


def git_snapshot(command: str, cwd: str) -> dict | None:
    item = git_creation(command, cwd)
    if item is None:
        return None
    path, branch = item["path"], item["branch"]
    repo = Repository(item["cwd"])
    try:
        if path:
            try:
                os.lstat(path)
            except FileNotFoundError:
                pass
            else:
                return None
            path = os.path.realpath(path)
        rows = repo.worktrees()
        if any(os.path.realpath(row["worktree"]) == path for row in rows):
            return None
        if branch and repo.branch_ref(branch):
            branch = None
        if not (path or branch):
            return None
        main = rows[0]["worktree"]
        common = repo.read("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        return {"command": command, "cwd": cwd, "main": main, "common": common, "path": path, "branch": branch}
    except (GitError, OSError, ValueError):
        return None


def successful_git_tool(event: dict, *, claude: bool) -> bool:
    response = event.get("tool_response")
    if isinstance(response, dict):
        if response.get("interrupted") or response.get("isError") or response.get("is_error"):
            return False
        if type(code := response.get("exit_code")) is int:
            return code == 0
        response = response.get("output", response.get("stdout"))
    if isinstance(response, str) and response.startswith("Chunk ID:"):
        header = re.split(r"\n(?:Final output|Output):\n", response, maxsplit=1)[0]
        return bool(re.search(r"(?m)^Process exited with code 0$", header))
    if not claude and isinstance(event.get("tool_response"), str):
        # Codex 0.179.0 sends only the output text, with no exit code. Git reports a failure on a `fatal:` or
        # `error:` line; otherwise the command counts as finished, and confirm_git_creation checks the new worktree.
        return not GIT_FAILURE.search(event["tool_response"])
    return claude and isinstance(event.get("tool_response"), dict) and isinstance(
        event["tool_response"].get("stdout"), str)


def confirm_git_creation(item: dict) -> dict | None:
    path, branch, main = item["path"], item["branch"], item["main"]
    repo = Repository(main)
    try:
        if repo.read("rev-parse", "--path-format=absolute", "--git-common-dir").strip() != item["common"]:
            return None
        if path:
            row = next((row for row in repo.worktrees()[1:] if row["worktree"] == path), None)
            if row is None:
                return None
            if branch and row.get("branch") != f"refs/heads/{branch}":
                return None
            return {"path": path, "main": main, "common": item["common"], "branch": branch,
                    "birth": repo.branch_birth(row["branch"]) if branch else None,
                    "identity": git_identity(os.path.join(path, ".git"))}
        if branch and repo.branch_ref(branch):
            return {"main": main, "common": item["common"], "branch": branch,
                    "birth": repo.branch_birth(f"refs/heads/{branch}")}
    except (GitError, OSError, ValueError):
        return None
    return None


def run_seconds() -> float:
    """The time after which a detached run ends itself and everything it started, `HEI5ENBUG_CLEANUP_RUN_SECONDS`."""
    try:
        value = float(os.environ.get("HEI5ENBUG_CLEANUP_RUN_SECONDS", DEFAULT_RUN_SECONDS))
    except ValueError:
        return DEFAULT_RUN_SECONDS
    return value if value > 0 else DEFAULT_RUN_SECONDS


def option_values(arguments: list[str], name: str) -> list[str]:
    """Return the value of each `name` option in `arguments`, written as `name value` or `name=value`."""
    values = []
    for index, token in enumerate(arguments):
        if token == name and index + 1 < len(arguments):
            values.append(arguments[index + 1])
        elif token.startswith(f"{name}="):
            values.append(token[len(name) + 1 :])
    return values


def has_option(arguments: list[str], *names: str) -> bool:
    return any(token in names or token.startswith(tuple(f"{name}=" for name in names)) for token in arguments)


def last_value(arguments: list[str], name: str) -> str | None:
    values = option_values(arguments, name)
    return values[-1] if values else None


def literal(value: str | None) -> str | None:
    return value if value and "$" not in value and "`" not in value else None


def starts_agent(command: str | None) -> bool:
    words = command.strip().split("&&")[-1].split() if command else []
    return bool(words) and os.path.basename(words[0]) in HOST_PROGRAMS


def parse_command(command: str) -> tuple[list[dict], list[dict]]:
    """Return the worktrees a command creates and the agent sessions it starts in a named worktree.

    A created worktree is `{repo, agent, worker}`; an agent start is `{selector, worker}`. The output of the command
    is never read, and a repository or worktree selector that holds a variable or a substitution is dropped.
    """
    creates: list[dict] = []
    agents: list[dict] = []
    for tokens in segments_of(command):
        arguments = orca_arguments(tokens)
        if arguments is None:
            continue
        words = [token for token in arguments if not token.startswith("-")][:2]
        target = literal(last_value(arguments, "--worktree"))
        if words == ["worktree", "create"]:
            creates.append({"repo": literal(last_value(arguments, "--repo")), "agent": has_option(arguments, "--agent"),
                            "worker": False})
        elif words == ["orchestration", "worker-start"]:
            if target in NEW_WORKTREES:
                creates.append({"repo": literal(last_value(arguments, "--repo")), "agent": True, "worker": True})
            elif target and target not in OWN_WORKTREES and has_option(arguments, "--agent", "--terminal"):
                agents.append({"selector": target, "worker": True})
        elif words == ["terminal", "create"]:
            if target and target not in OWN_WORKTREES and starts_agent(last_value(arguments, "--command")):
                agents.append({"selector": target, "worker": False})
        elif words == ["agent", "launch"] and target and target not in OWN_WORKTREES:
            agents.append({"selector": target, "worker": False})
    return creates, agents


def window_of(now: float, duration_ms: object) -> tuple[float, float]:
    """The time a command ran in: its reported duration, else a fixed span before the end, widened by a short slack."""
    if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool) and duration_ms >= 0:
        start = now - duration_ms / 1000
    else:
        start = now - FALLBACK_WINDOW_SECONDS
    return start - SLACK_SECONDS, now + SLACK_SECONDS


def created_during(record: dict, create: dict) -> bool:
    lineage = record.get("lineage")
    value = lineage.get("createdAt") if isinstance(lineage, dict) else None
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and float(create.get("start", 0)) <= value / 1000 <= float(create.get("end", 0)))


def result_path(state_path: Path) -> Path:
    return state_path.with_name(f"{state_path.stem}.cleanup.json")


def lock_path(state_path: Path) -> Path:
    return state_path.with_name(f"{state_path.stem}.cleanup.lock")


@contextmanager
def status_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".state.lock").open("a", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def read_results(path: Path) -> dict:
    """The run's result file, or an empty result when it is missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    data = data if isinstance(data, dict) else {}
    entries = data.get("entries") if isinstance(data.get("entries"), dict) else {}
    entries = {key: value for key, value in entries.items() if isinstance(value, dict)}
    notices = data.get("notices") if isinstance(data.get("notices"), list) else []
    removed = data.get("removed") if isinstance(data.get("removed"), list) else []
    return {"entries": entries, "notices": notices, "removed": removed, "analysis": bounded_analysis(data.get("analysis"))}


def bounded_analysis(value: object) -> dict:
    """The newest `MAX_RECORDS` well-formed analysis records of a result file, by the time each was made."""
    records = {key: item for key, item in (value if isinstance(value, dict) else {}).items()
               if isinstance(item, dict) and isinstance(item.get("fingerprint"), dict)
               and isinstance(item.get("proof"), dict) and isinstance(item.get("at"), (int, float))
               and not isinstance(item["at"], bool)}
    newest = sorted(records, key=lambda key: records[key]["at"])[-MAX_RECORDS:]
    return {key: records[key] for key in newest}


def write_results(path: Path, results: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".orca-cleanup-", dir=path.parent)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(results, stream, ensure_ascii=False)
    os.replace(temporary, path)


def lock_is_live(path: Path) -> bool:
    """True while a run holds the lock: its process exists, or it was claimed moments ago and has not started."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - float(data["started"])
        pid = data.get("pid")
    except (ValueError, KeyError, TypeError):
        try:
            return time.time() - path.stat().st_mtime < CLAIM_SECONDS
        except OSError:
            return False
    except OSError:
        return False
    if age > run_seconds() + LOCK_GRACE_SECONDS:
        return False
    if pid is None:
        return age < CLAIM_SECONDS
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def run_active(state_path: Path) -> bool:
    return lock_is_live(lock_path(state_path))


def needs_run(creates: list[dict], agent_count: int, results: dict) -> bool:
    """True when a created worktree is neither removed nor kept for good, or an agent start may change a left one."""
    for create in creates:
        entry = results["entries"].get(str(create.get("seq")))
        if not isinstance(entry, dict):
            return True
        if entry.get("state") in DONE_STATES or entry.get("done") is True:
            continue
        if entry.get("state") in ("left", "waiting"):
            if agent_count > int(entry.get("agents_seen") or 0):
                return True
            continue
        if entry_due(entry):
            return True
    return False


def entry_due(entry: dict) -> bool:
    return (not entry.get("done") and entry.get("state") not in DONE_STATES
            and (entry.get("state") != "kept" or entry.get("retry_at", 0) <= time.time()))


def retry_at(results: dict) -> float | None:
    dates = [entry["retry_at"] for entry in results["entries"].values()
             if isinstance(entry, dict) and entry.get("state") == "kept" and not entry.get("done")
             and isinstance(entry.get("retry_at"), (int, float))]
    return min(dates, default=None)


def schedule_recheck(state_path: Path) -> None:
    with state_path.with_suffix(".retry.lock").open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            subprocess.Popen(
                [sys.executable, "-B", str(RUN_SCRIPT), str(state_path), "--recheck"],
                cwd=os.path.sep, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                pass_fds=(lock.fileno(),), start_new_session=True,
            )
        except OSError:
            pass


def claim(lock: Path) -> bool:
    for _ in range(2):
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if lock_is_live(lock):
                return False
            lock.unlink(missing_ok=True)
            continue
        except OSError:
            return False
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({"pid": None, "started": time.time()}, stream)
        return True
    return False


def start_run(state_path: Path, close_terminals: bool = False, *, discover_idle: bool = False,
              target: str | None = None) -> bool:
    """Start the detached run in a process session of its own, so it survives the closing of the session's terminal."""
    lock = lock_path(state_path)
    if not claim(lock):
        return False
    try:
        subprocess.Popen(
            [sys.executable, "-B", str(RUN_SCRIPT), str(state_path),
             *(["--close-terminals"] if close_terminals else []),
             *(["--discover-idle"] if discover_idle else []), *(["--target", target] if target else [])],
            cwd=os.path.sep, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, start_new_session=True,
            env={**os.environ, "ORCA_TERMINAL_HANDLE": ""} if target else None,
        )
    except OSError:
        lock.unlink(missing_ok=True)
        return False
    return True


def unseen_notices(results: dict, seen: int) -> list[dict]:
    return [item for item in results["notices"]
            if isinstance(item, dict) and isinstance(item.get("seq"), int) and item["seq"] > seen
            and isinstance(item.get("text"), str)]


def notice_line(notices: list[dict], herdr: bool = False) -> str:
    return ("Herdr cleanup: " if herdr else "Orca cleanup: ") + " ".join(item["text"] for item in notices)


def inventory_hash(checkout: Repository) -> str:
    """A hash of the checkout's index and file inventory, read without taking a Git lock."""
    digest = hashlib.sha256()
    for arguments in (("ls-files", "-s", "-z"), ("status", "--porcelain=v2", "-z", "--untracked-files=all")):
        digest.update(checkout.read(*arguments).encode("utf-8", "surrogateescape"))
        digest.update(b"\0\0")
    return digest.hexdigest()


def worktree_fingerprint(checkout: Repository | None, oid: str, branch: str | None, upstream: str | None) -> dict:
    """What the fetched-base analysis of one checkout or local branch depends on besides the fetched base."""
    return {"head": oid, "inventory": inventory_hash(checkout) if checkout else None, "branch": branch,
            "upstream": upstream}


def analysis_key(repo: Repository, checkout: Repository | None, branch: str | None) -> str:
    return "\t".join((repo.path, checkout.path if checkout else "", branch or ""))


def reusable_proof(results: dict, key: str, fingerprint: dict, repo: Repository, now: float) -> dict | None:
    """The cached analysis proof when its worktree fingerprint, fetched base ref, and age all still match.

    The local oid of the cached base ref is read without fetching, so a changed base or a base that cannot be read
    never reuses the proof.
    """
    cached = results["analysis"].get(key)
    if not cached or not 0 <= now - cached["at"] < ANALYSIS_SECONDS:
        return None
    base = cached["fingerprint"].get("base")
    try:
        current = {**fingerprint, "base": base, "base_oid": repo.oid(base) if isinstance(base, str) else None}
    except GitError:
        return None
    return cached["proof"] if current == cached["fingerprint"] else None


def with_analysis(results: dict, key: str, fingerprint: dict, proof: dict, repo: Repository, now: float) -> dict:
    """The results with this analysis recorded, or unchanged when the base ref cannot be read."""
    base = proof.get("base")
    try:
        base_oid = repo.oid(base)
    except (GitError, TypeError):
        return results
    record = {"at": now, "fingerprint": {**fingerprint, "base": base, "base_oid": base_oid}, "proof": proof}
    return {**results, "analysis": bounded_analysis({**results["analysis"], key: record})}
