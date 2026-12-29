#!/usr/bin/env python3
"""Remove finished Orca workspaces and Git items from a detached process."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import orca_cleanup_state as shared  # noqa: E402
import orca_status_hook as hook  # noqa: E402
import orca_terminal_cleanup  # noqa: E402
from git_content_check import FAIL, NOT_APPLICABLE, PASS, GitError, Repository  # noqa: E402

REGENERABLE = ("__pycache__", ".pytest_cache", "node_modules", "build", "dist", ".gradle", "*.tsbuildinfo")
STEP_SECONDS = float(os.environ.get("HEI5ENBUG_CLEANUP_STEP_SECONDS", "30"))
PAGES = 5
RUN_BINDING = ("ORCA_TERMINAL_HANDLE", "ORCA_WORKTREE_ID")


class Keep(Exception):
    """The check that keeps a worktree: its id, the reason shown, and whether no later run can change it."""

    def __init__(self, check: str, reason: str, done: bool = False) -> None:
        super().__init__(reason)
        self.check, self.reason, self.done = check, reason, done


def orca(*arguments: str) -> dict | None:
    return hook.orca_run(*arguments, timeout=STEP_SECONDS)


def command(argv: list[str], *, input_text: str | None = None) -> tuple[int, str, str]:
    try:
        done = subprocess.run(
            argv, input=input_text, stdin=subprocess.DEVNULL if input_text is None else None,
            capture_output=True, encoding="utf-8", errors="surrogateescape", timeout=STEP_SECONDS, check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return 124, "", ""
    return done.returncode, done.stdout, done.stderr


def short_branch(record: dict) -> str:
    return str(record.get("branch") or "").removeprefix("refs/heads/")


def worktrees_of(*arguments: str) -> list[dict] | None:
    payload = hook.orca_run("worktree", "list", *arguments, timeout=STEP_SECONDS)
    try:
        result = payload["result"]
        rows = result["worktrees"]
    except (KeyError, TypeError):
        return None
    scope = result.get("hostScope")
    if (not isinstance(rows, list) or result.get("truncated") or result.get("totalCount", len(rows)) != len(rows)
            or isinstance(scope, dict) and "local" in (scope.get("omittedHostIds") or [])):
        return None
    return rows if all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in rows) else None


def resolve(create: dict, claimed: set[str]) -> tuple[str | None, bool]:
    """Return the id of the worktree the recorded command created, and whether the answer is final.

    Exactly one non-main worktree of the named repository whose creation time lies inside the command's run and that no
    earlier command of the session claimed counts; any other count records nothing, and an Orca failure leaves the
    question open.
    """
    arguments = ["--repo", create["repo"]] if create.get("repo") else []
    rows = worktrees_of(*arguments)
    if rows is None:
        return None, False
    found = [row["id"] for row in rows if not row.get("isMainWorktree") and row["id"] not in claimed
             and shared.created_during(row, create)]
    return (found[0], True) if len(found) == 1 else (None, True)


def matches(selector: str, record: dict) -> bool:
    kind, _, value = selector.partition(":")
    if kind == "id":
        return record["id"] == value
    if kind == "path":
        return bool(record.get("path")) and os.path.realpath(record["path"]) == os.path.realpath(value)
    if kind == "branch":
        return short_branch(record) == value.removeprefix("refs/heads/")
    if kind == "name":
        return record.get("displayName") == value
    return False


def processes_inside(path: str) -> bool | None:
    """True when a process has its working directory inside `path`, None when that cannot be read."""
    base = os.path.realpath(path)
    mine = os.getpid()
    directories: list[str] = []
    if os.path.isdir("/proc/self"):
        for name in os.listdir("/proc"):
            if name.isdigit() and int(name) != mine:
                try:
                    if os.stat(f"/proc/{name}").st_uid == os.geteuid():
                        directories.append(os.readlink(f"/proc/{name}/cwd"))
                except (FileNotFoundError, ProcessLookupError):
                    continue
                except OSError:
                    return None
    else:
        try:
            result = subprocess.run(["lsof", "-d", "cwd", "-Fpn"], capture_output=True, text=True,
                                    timeout=STEP_SECONDS, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode or not result.stdout:
            return None
        pid = None
        for line in result.stdout.splitlines():
            if line.startswith("p"):
                pid = int(line[1:]) if line[1:].isdigit() else None
            elif line.startswith("n") and pid != mine:
                directories.append(line[1:])
    return any(hook.inside(os.path.realpath(item), base) for item in directories)


def dispatch_states(worktree_id: str) -> list[str] | None:
    """The state of every Dispatch Orca lists for the worktree, or None when the list cannot be read."""
    states: list[str] = []
    cursor = None
    for _ in range(PAGES):
        payload = hook.orca_run(
            "orchestration", "worker-list", "--limit", "100", *(["--cursor", cursor] if cursor else []),
            timeout=STEP_SECONDS, env={key: value for key, value in os.environ.items() if key not in RUN_BINDING},
        )
        try:
            result = payload["result"]
            rows = result["workers"]
        except (KeyError, TypeError):
            return None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            return None
        scope = result.get("scope")
        if isinstance(scope, dict) and scope.get("source") != "all":
            return None
        for row in rows:
            if row.get("workspace") == worktree_id:
                outcome = row.get("outcome")
                states.append(str(outcome or row.get("state")))
        cursor = result.get("nextCursor") if isinstance(result, dict) else None
        if not cursor:
            return states
    return None


def check_contents(repo: Repository) -> None:
    out = repo.read("status", "--porcelain", "-z", "--untracked-files=all", "--ignore-submodules=none", "--ignored=matching")
    for line in filter(None, out.split("\0")):
        if not line.startswith("!! "):
            raise Keep("uncommitted", "it has an uncommitted change")
        ignored = line[3:]
        name = ignored.rstrip("/").rsplit("/", 1)[-1]
        if not any(fnmatch.fnmatchcase(name, pattern) for pattern in REGENERABLE):
            raise Keep("ignored", f"`{ignored}` is ignored and not a regenerable name")


def checkout_matches(checkout: Repository, oid: str, ref: str | None, common: str, identity: list[int]) -> bool:
    if (checkout.read("rev-parse", "--path-format=absolute", "--git-common-dir").strip() != common
            or shared.git_identity(os.path.join(checkout.path, ".git")) != identity):
        return False
    code, branch, _ = checkout.command("symbolic-ref", "-q", "HEAD")
    return checkout.oid("HEAD") == oid and ((code == 1 and ref is None) or (code == 0 and branch.strip() == ref))


def check_merged(repo: Repository, oid: str, branch: str | None, upstream: str | None) -> dict:
    try:
        base = repo.resolve_base(branch)
    except GitError as error:
        raise Keep("fetch" if str(error).startswith("git fetch") and not str(error).endswith("124") else "git",
                   "the fetched base could not be read") from error
    pushed = repo.pushed(oid, upstream)
    if pushed["status"] == FAIL and base.pr_state != "OPEN":
        raise Keep("unpushed", f"{pushed['value']} commit(s) are not pushed")
    content = repo.content(oid, base)
    if content["status"] != PASS:
        raise Keep("content", f"the content check did not find its work in `{base.ref}`")
    if base.pr_state not in (None, "MERGED", "CLOSED"):
        raise Keep("pull-request", "its pull request is open or its state could not be confirmed")
    if pushed["status"] not in (PASS, NOT_APPLICABLE):
        raise Keep("unpushed", "the push check could not be confirmed")
    return {**content["value"], "target": base.ref.removeprefix(f"refs/remotes/{base.remote}/")}


def terminals_of(record: dict, owned: list[dict], idle: bool) -> list[dict]:
    host = record.get("hostId") or record.get("executionHostId") or "local"
    rows = orca_terminal_cleanup.worktree_terminals(orca, record["id"], host)
    if rows is None:
        raise Keep("orca", "Orca did not list its terminals")
    if any(row["handle"] == os.environ.get("ORCA_TERMINAL_HANDLE") for row in rows):
        raise Keep("own-worktree", "this session's terminal is in it", done=True)
    if any(row.get("agentIdentity") for row in rows):
        raise Keep("agent-open", "an agent session is still open in it")
    recorded = {row.get("handle") for row in owned if row.get("worktreeId") == record["id"]}
    if any(row["handle"] in recorded for row in rows):
        raise Keep("terminal", "a recorded terminal there remains open")
    if not all(idle_terminal(row, idle) for row in rows):
        raise Keep("terminal", "a terminal in it is not an empty idle shell")
    return rows


def idle_terminal(row: dict, idle: bool) -> bool:
    if (row.get("process") or row.get("draft") or row.get("agentIdentity")
            or row.get("connected") is False or row.get("writable") is False):
        return False
    if not idle:
        return orca_terminal_cleanup.never_used(orca, row["handle"], row.get("ptyId"))
    if isinstance(row.get("ptyId"), str):
        return orca_terminal_cleanup.idle_shell(orca, row["handle"], row["ptyId"])
    return orca_terminal_cleanup.never_used(orca, row["handle"])


def check_agents(worktree_id: str) -> None:
    payload = orca("agent", "list", "--worktree", f"id:{worktree_id}")
    try:
        result = payload["result"]
        agents = result["agents"]
    except (KeyError, TypeError):
        raise Keep("agent-open", "Orca did not list the agents") from None
    scope = result.get("hostScope")
    if result.get("truncated") or not isinstance(agents, list) or (
        isinstance(scope, dict) and "local" in (scope.get("omittedHostIds") or [])
    ):
        raise Keep("agent-open", "Orca did not list all the agents")
    if any(not isinstance(agent, dict) or agent.get("kind") != "terminal" or agent.get("state") != "done"
           for agent in agents):
        raise Keep("agent-open", "an agent session is still open in it")


def confirm_quiet(record: dict) -> None:
    deadline = time.monotonic() + min(3.0, STEP_SECONDS)
    while True:
        found = processes_inside(record["path"])
        if found is None:
            raise Keep("process", "it could not be read whether a process runs there")
        if not found or time.monotonic() >= deadline:
            break
        time.sleep(0.3)
    if found:
        raise Keep("process", "a process still has its working directory in it")
    if not record.get("id"):
        return
    payload = orca("ports", "--worktree", f'id:{record["id"]}')
    try:
        ports = payload["result"]["ports"]
    except (KeyError, TypeError):
        raise Keep("listener", "Orca did not list its ports") from None
    if not isinstance(ports, list) or ports:
        raise Keep("listener", "a process listens on a port there")


def repo_name(record: dict, rows: list[dict]) -> str:
    main = next((row for row in rows if row.get("repoId") == record.get("repoId") and row.get("isMainWorktree")), None)
    return os.path.basename(main["path"]) if main and main.get("path") else str(record.get("repoId"))


def is_local(record: dict) -> bool:
    return (record.get("hostId") or record.get("executionHostId") or "local") == "local"


def ticket_refs(record: dict) -> set[str]:
    refs = set()
    for key in ("displayName", "branch"):
        refs.update(match.group() for match in hook.BRANCH_TICKET.finditer(str(record.get(key) or "")))
    for key in ("references", "linkedItems"):
        items = record.get(key)
        for item in items if isinstance(items, list) else []:
            link = item.get("url") if isinstance(item, dict) else item
            if isinstance(link, str) and link.startswith(("https://", "http://")):
                refs.add(link)
    return refs


def checked_out(rows: list[dict], branch: str) -> bool:
    return any(row.get("branch") == f"refs/heads/{branch}" for row in rows)


class Run:
    def __init__(self, state_path: Path, deadline: float, target: str | None = None) -> None:
        self.state_path = state_path
        self.deadline = deadline
        self.results_path = shared.result_path(state_path)
        self.results = shared.read_results(self.results_path)
        state = hook.State.read(state_path)
        self.creates = [item for item in state.creates if type(item.get("seq")) is int]
        self.git_items = [item for item in state.git_items if type(item.get("seq")) is int
                          and item["seq"] <= state.git_stage]
        self.agents = [item for item in state.agents if isinstance(item.get("selector"), str)]
        self.cwd = state.cwd
        self.title = state.tab_title
        self.target = target
        self.repos: dict[str, Repository] = {}

    def save(self) -> None:
        shared.write_results(self.results_path, self.results)

    def notice(self, entry: dict, fingerprint: str, text: str) -> None:
        if entry.get("noticed") == fingerprint:
            return
        entry["noticed"] = fingerprint
        sequence = 1 + max([item.get("seq", 0) for item in self.results["notices"] if isinstance(item, dict)] or [0])
        self.results["notices"].append({"seq": sequence, "text": text})

    def agent_ran(self, create: dict, record: dict) -> bool:
        return bool(create.get("agent")) or any(matches(item["selector"], record) for item in self.agents)

    def worker_ran(self, create: dict, record: dict) -> bool:
        return bool(create.get("worker")) or any(item.get("worker") and matches(item["selector"], record)
                                                 for item in self.agents)

    def removed_before(self, record: dict) -> bool:
        return any(isinstance(item, dict) and (item.get("id") == record["id"] or (
            item.get("repoId") == record.get("repoId") and item.get("branch") and item["branch"] == short_branch(record)))
                   for item in self.results["removed"])

    def merged(self, repo: Repository, checkout: Repository | None, oid: str, branch: str | None,
               upstream: str | None) -> dict:
        """The fetched-base proof of a checkout or branch, reused for an unchanged fingerprint within 30 minutes."""
        key = shared.analysis_key(repo, checkout, branch)
        fingerprint = shared.worktree_fingerprint(checkout, oid, branch, upstream)
        proof = shared.reusable_proof(self.results, key, fingerprint, repo, time.time())
        if proof is not None:
            return proof
        proof = check_merged(repo, oid, branch, upstream)
        self.results = shared.with_analysis(self.results, key, fingerprint, proof, repo, time.time())
        return proof

    def protects_cwd(self, path: str) -> bool:
        return bool(self.cwd and hook.inside(os.path.realpath(self.cwd), os.path.realpath(path)))

    def repository(self, main: str) -> Repository:
        main = os.path.realpath(main)
        if main not in self.repos:
            self.repos[main] = Repository(main, command)
        return self.repos[main]

    def remove_branch(self, repo: Repository, branch: str, oid: str, base: dict, entry: dict) -> None:
        current = repo.branch_ref(branch)
        if current is None:
            return
        ref, _ = current
        if branch == base["target"]:
            raise Keep("base-branch", "it is the base branch", done=True)
        if checked_out(repo.worktrees(), branch):
            raise Keep("checked-out", "its branch is checked out in a worktree")
        code, _, _ = repo.command("update-ref", "-d", ref, oid)
        if code:
            raise Keep("changed", "its local branch could not be deleted at the verified commit")
        if repo.branch_ref(branch) is not None:
            return
        code, _, error = repo.command("config", "--remove-section", f"branch.{branch}")
        if code and "no such section" not in error:
            self.notice(entry, "branch-config", f"Could not remove the local Git configuration for `{branch}`.")

    def check(self, create: dict, entry: dict, record: dict, rows: list[dict], idle: bool = False) -> None:
        path = record.get("path")
        if not isinstance(path, str) or not os.path.isabs(path) or not is_local(record):
            raise Keep("position", "its local path could not be confirmed", done=True)
        if record.get("isMainWorktree"):
            raise Keep("main-clone", "it is a repository's main clone", done=True)
        if self.protects_cwd(path):
            raise Keep("own-worktree", "this session works in it", done=True)
        if self.removed_before(record):
            raise Keep("created-again", "it was created again after the hook removed that branch's worktree", done=True)
        if record.get("childWorktreeIds") or any(row.get("parentWorktreeId") == record["id"] for row in rows):
            raise Keep("has-children", "it has a child worktree")
        states = dispatch_states(record["id"])
        if states is None or (not states and self.worker_ran(create, record)) or any(
            state != "succeeded" for state in states
        ):
            raise Keep("dispatch", "a worker Dispatch there did not succeed or cannot be read")
        check_agents(record["id"])
        handles = terminals_of(record, hook.State.read(self.state_path).terminals, idle)
        checkout = Repository(path, command)
        main = next((row for row in rows if row.get("repoId") == record.get("repoId")
                     and row.get("isMainWorktree") and isinstance(row.get("path"), str) and is_local(row)), None)
        if main is None or os.path.realpath(main["path"]) == os.path.realpath(path):
            raise Keep("position", "its main clone could not be confirmed", done=True)
        repo = self.repository(main["path"])
        current = next((row for row in repo.worktrees() if os.path.realpath(row["worktree"]) == os.path.realpath(path)),
                       None)
        if current is None or current.get("bare") is not None:
            raise Keep("position", "Git did not list the linked worktree")
        ref = current.get("branch")
        branch = ref.removeprefix("refs/heads/") if ref else None
        registered = repo.branch_ref(branch) if branch else None
        if (branch and registered is None) or (branch or "") != short_branch(record):
            raise Keep("position", "Git and Orca did not agree on its branch")
        oid = checkout.oid("HEAD")
        common = repo.read("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        identity = shared.git_identity(os.path.join(path, ".git"))
        if not checkout_matches(checkout, oid, ref, common, identity):
            raise Keep("position", "its checkout did not match the registered worktree")
        check_contents(checkout)
        proof = self.merged(repo, checkout, oid, branch, registered[1] if registered else None)
        if branch == proof["target"]:
            raise Keep("base-branch", "it is the base branch", done=True)
        for terminal in handles:
            if not idle_terminal(terminal, idle):
                raise Keep("terminal", "a shell changed before it could be closed")
            if orca("terminal", "close", "--terminal", terminal["handle"]) is None:
                raise Keep("orca", "Orca could not close a terminal there")
        confirm_quiet(record)
        check_contents(checkout)
        if not checkout_matches(checkout, oid, ref, common, identity):
            raise Keep("changed", "its checkout changed during cleanup")
        if terminals_of(record, hook.State.read(self.state_path).terminals, idle):
            raise Keep("terminal", "a terminal opened during cleanup")
        check_agents(record["id"])
        entry.update({"proof": proof, "branch": branch})
        if branch:
            entry["branch_pending"] = {"branch": branch, "main": main["path"], "common": common,
                                       "oid": oid, "birth": repo.branch_birth(ref)}
            self.save()
        if orca("worktree", "rm", "--worktree", f'id:{record["id"]}') is None:
            raise Keep("orca", "Orca did not remove it")
        if any(os.path.realpath(row["worktree"]) == os.path.realpath(path) for row in repo.worktrees()):
            raise Keep("orca", "Git still lists the worktree after Orca reported removal")
        self.finish_removed(entry, record, rows)
        if branch:
            self.remove_branch(repo, branch, oid, proof, entry)
            entry.pop("branch_pending", None)
            self.notice(entry, "branch-deleted", f"Deleted the local branch `{branch}`.")

    def finish_removed(self, entry: dict, record: dict, rows: list[dict]) -> None:
        branch = short_branch(record)
        entry.update({"state": "removed", "done": True, "reason": None, "check": None})
        self.results["removed"].append({"id": record["id"], "repoId": record.get("repoId"), "branch": branch})
        proof = entry["proof"]
        self.notice(entry, "removed", f"Removed worktree `{branch or record['displayName']}` of "
                                      f"`{repo_name(record, rows)}`. Its work is in `{proof['base']}` "
                                      f"at `{proof['commit']}`.")

    def attempt(self, entry: dict, label: str, action) -> None:
        try:
            action()
        except GitError:
            self.keep(entry, label, Keep("git", "a Git check or command could not be confirmed"))
        except OSError:
            self.keep(entry, label, Keep("position", "a local path could not be read"))
        except (KeyError, TypeError, ValueError):
            self.keep(entry, label, Keep("unreadable", "a cleanup check returned unreadable data"))
        except Keep as error:
            self.keep(entry, label, error)
        finally:
            self.save()

    def keep(self, entry: dict, label: str, error: Keep) -> None:
        waiting = not error.done and error.check in ("agent-open", "terminal")
        entry.update(state="waiting" if waiting else "kept", check=error.check, reason=error.reason, done=error.done,
                     retry_at=None if waiting else time.time() + shared.RECHECK_SECONDS)
        self.notice(entry, f"kept:{error.check}", f"Kept {label}: {error.reason}.")

    def handle(self, create: dict, rows: list[dict], scoped: set[str]) -> None:
        entry = self.results["entries"].setdefault(str(create["seq"]), {"state": "pending"})
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        if not entry.get("worktree_id"):
            claimed = {item.get("worktree_id") for item in self.results["entries"].values()
                       if isinstance(item, dict) and item.get("state") not in ("removed", "gone")}
            found, final = resolve(create, claimed)
            if not final:
                return
            if found is None:
                entry.update({"state": "none", "done": True})
                return
            if self.target and found != self.target:
                return
            entry["worktree_id"] = found
        if self.target and entry["worktree_id"] != self.target:
            return
        record = next((row for row in rows if row["id"] == entry["worktree_id"]), None)
        if record is None:
            self.finish_pending_branch(entry)
            return
        if self.target:
            entry["goal"] = True
        idle = record["id"] in scoped or entry.get("goal") is True
        if not idle and not self.agent_ran(create, record):
            entry.update({"state": "left", "agents_seen": len(self.agents)})
            return
        entry["agents_seen"] = len(self.agents)
        self.attempt(entry, f"`{short_branch(record)}` of `{repo_name(record, rows)}`",
                     lambda: self.check(create, entry, record, rows, idle))

    def finish_pending_branch(self, entry: dict) -> None:
        item = entry.get("branch_pending")
        if item:
            self.attempt(entry, f"local branch `{item['branch']}`", lambda: self.check_git(item, entry, []))
            if entry["state"] == "removed":
                entry.pop("branch_pending", None)
        else:
            entry.update(state="gone", done=True)

    def check_git(self, item: dict, entry: dict, rows: list[dict]) -> None:
        branch, path = item.get("branch"), item.get("path")
        label = f"Git worktree `{path}`" if path else f"local branch `{branch}`"
        repo = self.repository(item["main"])
        common = repo.read("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        if item.get("common", common) != common:
            raise Keep("position", "its Git repository changed", done=True)
        registered = repo.branch_ref(branch) if branch else None
        if registered and (not item.get("birth") or repo.branch_birth(registered[0]) != item["birth"]):
            raise Keep("changed", "its local branch could not be identified as the one recorded", done=True)
        if path:
            if self.protects_cwd(path) or any(isinstance(row.get("path"), str)
                                             and os.path.realpath(row["path"]) == path for row in rows):
                raise Keep("position", "its worktree is current or managed by Orca")
            worktrees = repo.worktrees()
            if any(row["worktree"] != path and hook.inside(row["worktree"], path) for row in worktrees):
                raise Keep("has-children", "it has a child worktree")
            record = next((row for row in worktrees[1:] if row["worktree"] == path), None)
            if record is None:
                self.finish_pending_branch(entry)
                return
            identity = item.get("identity")
            if "locked" in record or not isinstance(identity, list):
                raise Keep("position", "its Git worktree changed or is locked", done=True)
            ref = record.get("branch")
            checkout = Repository(path, command)
            if branch and (ref != f"refs/heads/{branch}" or registered is None):
                raise Keep("changed", "its checked-out branch changed", done=True)
            if ref and not branch:
                branch = ref.removeprefix("refs/heads/")
                registered = repo.branch_ref(branch)
                if registered is None:
                    raise Keep("git", "its checked-out branch could not be read")
            oid = checkout.oid("HEAD")
            if not checkout_matches(checkout, oid, ref, common, identity):
                raise Keep("position", "its checkout did not match the recorded worktree", done=True)
            check_contents(checkout)
        else:
            if not registered:
                entry.update(state="gone", done=True)
                return
            if checked_out(repo.worktrees(), branch):
                raise Keep("checked-out", "its branch is checked out in a worktree")
            oid = repo.oid(registered[0])
            if item.get("oid", oid) != oid:
                raise Keep("changed", "its local branch changed after worktree removal", done=True)

        proof = self.merged(repo, checkout if path else None, oid, branch, registered[1] if registered else None)
        if branch == proof["target"]:
            raise Keep("base-branch", "it is the base branch", done=True)
        if path:
            self.release(path)
            confirm_quiet({"path": path})
            check_contents(checkout)
            if not checkout_matches(checkout, oid, ref, common, identity):
                raise Keep("changed", "its checkout changed during cleanup")
            if item.get("branch"):
                entry["branch_pending"] = {"branch": branch, "main": item["main"], "common": common, "oid": oid,
                                           "birth": item["birth"]}
                self.save()
            repo.read("worktree", "remove", "--", path)
            self.after_removal(path)
        if item.get("branch"):
            self.remove_branch(repo, branch, oid, proof, entry)
            entry.pop("branch_pending", None)
        entry.update(state="removed", done=True, reason=None, check=None)
        self.notice(entry, "removed", f"Removed {label}. Its work is in `{proof['base']}` at `{proof['commit']}`.")

    def release(self, path: str) -> None:
        """Free a Git worktree from the terminals an app shows in it, or keep it. Orca lists none for a Git-only worktree."""

    def after_removal(self, path: str) -> None:
        """Tidy what an app still shows for a removed Git worktree."""

    def scope(self, rows: list[dict]) -> set[str]:
        current = max((row for row in rows if row.get("path") and self.protects_cwd(row["path"])),
                      key=lambda row: len(row["path"]), default=None)
        if current is None:
            return set()
        references = ticket_refs(current)
        references.update(ticket_refs({"displayName": self.title}))
        return {row["id"] for row in rows if not row.get("isMainWorktree") and row["id"] != current["id"]
                and row.get("kind") != "folder" and is_local(row)
                and ((current.get("repoId") and row.get("repoId") == current["repoId"])
                     or ticket_refs(row) & references)}

    def close_owned_terminals(self) -> None:
        for row in hook.State.read(self.state_path).terminals:
            if time.monotonic() > self.deadline:
                return
            if row.get("keep") or not isinstance(row.get("handle"), str):
                continue
            with shared.status_lock(self.state_path):
                state = hook.State.read(self.state_path)
                record = hook.owned_record(state, row["handle"])
                if record == row:
                    hook.close_recorded(state, record, orca)

    def run(self, close_terminals: bool = False, discover_idle: bool = False) -> None:
        if os.environ.get("ORCA_PAIRING_CODE") or os.environ.get("ORCA_ENVIRONMENT", "local") not in ("", "local"):
            return
        if close_terminals:
            self.close_owned_terminals()
        entries = self.results["entries"]
        tracked = {str(item["seq"]) for item in self.creates + self.git_items}
        for key, entry in entries.items():
            if key.isdecimal() and key not in tracked and not entry.get("done"):
                entry.update(state="gone", done=True)
        pending = []
        for item in self.creates:
            entry = entries.get(str(item["seq"]), {})
            if shared.entry_due(entry) or (self.target and entry.get("worktree_id") == self.target
                                           and entry.get("check") in ("agent-open", "terminal")):
                pending.append(item)
        git_items = [item for item in self.git_items if shared.entry_due(entries.get(str(item["seq"]), {}))]
        idle_ids = {key.removeprefix("idle:") for key, entry in entries.items()
                    if key.startswith("idle:") and shared.entry_due(entry)}
        if not (self.target or pending or git_items or discover_idle or idle_ids):
            self.save()
            return
        rows = worktrees_of("--limit", "1000")
        if rows is None:
            for entry in entries.values():
                if entry.get("state") == "kept" and shared.entry_due(entry):
                    entry["retry_at"] = time.time() + shared.RECHECK_SECONDS
            self.save()
            return
        scoped = self.scope(rows)
        for create in pending:
            if time.monotonic() > self.deadline:
                break
            self.handle(create, rows, scoped)
            self.save()
        if self.target:
            return
        for item in git_items:
            if time.monotonic() > self.deadline:
                break
            entry = entries.setdefault(str(item["seq"]), {})
            label = f"`{item.get('path') or item['branch']}`"
            self.attempt(entry, label, lambda: self.check_git(item, entry, rows))
        claimed = {entry.get("worktree_id") for key, entry in entries.items() if not key.startswith("idle:")}
        available = {row["id"]: row for row in rows}
        for workspace in sorted((scoped if discover_idle else set()) | idle_ids):
            if time.monotonic() > self.deadline:
                break
            key = f"idle:{workspace}"
            if workspace in claimed or not shared.entry_due(entries.get(key, {})):
                continue
            entry = entries.setdefault(key, {})
            record = available.get(workspace)
            if record is None:
                self.finish_pending_branch(entry)
            elif workspace in scoped:
                self.attempt(entry, f"`{short_branch(record)}` of `{repo_name(record, rows)}`",
                             lambda: self.check({}, entry, record, rows, idle=True))
            else:
                entry.update(state="left", done=True)
        self.save()


def arm_watchdog(lock: Path) -> None:
    """End this run and every process it started after `run_seconds()`, whatever Orca or Git is doing."""

    def stop() -> None:
        lock.unlink(missing_ok=True)
        if os.getpgrp() == os.getpid():
            os.killpg(os.getpid(), signal.SIGKILL)
        os.kill(os.getpid(), signal.SIGKILL)

    timer = threading.Timer(shared.run_seconds(), stop)
    timer.daemon = True
    timer.start()


def recheck(state_path: Path) -> None:
    while (due := shared.retry_at(shared.read_results(shared.result_path(state_path)))) is not None:
        delay = due - time.time()
        if delay > 0:
            time.sleep(delay)
        elif shared.start_run(state_path):
            time.sleep(2)
        else:
            time.sleep(10)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("state_path", type=Path)
    parser.add_argument("--close-terminals", action="store_true")
    parser.add_argument("--discover-idle", action="store_true")
    parser.add_argument("--recheck", action="store_true")
    parser.add_argument("--target")
    args = parser.parse_args(argv[1:])
    state_path = args.state_path
    if args.recheck:
        recheck(state_path)
        return 0
    lock = shared.lock_path(state_path)
    try:
        lock.write_text(json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8")
    except OSError:
        return 1
    arm_watchdog(lock)
    try:
        kind = Run
        if hook.runs_in_herdr():
            from herdr_cleanup import HerdrRun as kind
        run = kind(state_path, time.monotonic() + shared.run_seconds() * 0.8, args.target)
        run.run(close_terminals=args.close_terminals, discover_idle=args.discover_idle)
        if shared.retry_at(run.results) is not None:
            shared.schedule_recheck(state_path)
    finally:
        lock.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
