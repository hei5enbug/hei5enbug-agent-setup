from __future__ import annotations

import fnmatch
import os
import sys
from pathlib import Path

import session_overview as overview

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from git_content_check import FAIL, NOT_APPLICABLE, PASS, UNREADABLE, GitError, Repository, result  # noqa: E402

INVENTORY_KEYS = ("git_worktrees", "prunable_worktrees", "local_branches")
NOT_IN_ORCA = "not_in_orca"


def worktree_records(data):
    records = []
    for block in data.strip("\0").split("\0\0"):
        fields = dict((key, value) for key, _, value in (line.partition(" ") for line in block.split("\0")))
        if not fields.get("worktree"):
            continue
        records.append({"path": fields["worktree"], "head": fields.get("HEAD"),
                        "branch": overview.branch_name(fields.get("branch")), "locked": "locked" in fields,
                        "lock_reason": fields.get("locked"), "prunable": "prunable" in fields, "bare": "bare" in fields})
    return records


def branch_records(data):
    branches = []
    for line in data.splitlines():
        ref, head, upstream = line.split("\0")
        branches.append({"branch": ref.removeprefix("refs/heads/"), "head": head, "upstream": upstream or None})
    return branches


def missing(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    return False


def inventory(runner, command, listed, warnings, scope=(), repos=None):
    """The Git worktrees and branches of Orca's repositories, or of `repos` when Orca was not read."""
    data = {key: [] for key in INVENTORY_KEYS}
    managed = {}
    if listed is None:
        return data, managed
    try:
        if repos is None:
            repos = overview.read_result(runner, command, ["repo", "list"]).get("repos")
        if not isinstance(repos, list):
            raise overview.OverviewError("orca repo list returned an unsupported repository list")
    except overview.OverviewError as error:
        warnings.append(f"Git inventory could not run: {error}")
        return data, managed
    registered = {os.path.realpath(row["path"]) for row in listed if isinstance(row, dict)
                  and row.get("hostId") in (None, "local") and isinstance(row.get("path"), str)}
    seen = set()
    selected = {os.path.realpath(path) for path in scope}
    for repo in repos:
        if not isinstance(repo, dict):
            continue
        path = repo.get("path")
        if repo.get("kind") == "folder" or not isinstance(path, str) or not os.path.isabs(path):
            continue
        canonical = os.path.realpath(path)
        if canonical in seen or (selected and canonical not in selected):
            continue
        seen.add(canonical)
        git = Repository(path, runner)
        try:
            worktrees = worktree_records(git.read("worktree", "list", "--porcelain", "-z"))
            branches = branch_records(git.read("for-each-ref", "--format=%(refname)%00%(objectname)%00%(upstream)", "refs/heads"))
        except (GitError, ValueError) as error:
            warnings.append(f"Git inventory for {path} could not be read: {error}")
            continue
        info = {"repo": repo.get("displayName") or Path(path).name, "repo_path": path}
        checked_out = {row["branch"] for row in worktrees}
        upstreams = {row["branch"]: row["upstream"] for row in branches}
        for record in worktrees[1:]:
            row = {**info, **record, "upstream": upstreams.get(record["branch"])}
            location = os.path.realpath(row["path"])
            if row["bare"]:
                continue
            try:
                absent = missing(row["path"])
            except OSError as error:
                warnings.append(f"Git worktree path could not be read: {error}")
                continue
            if absent and (row["prunable"] or row["locked"]):
                data["prunable_worktrees"].append(row)
            elif location in registered:
                managed[location] = row
            else:
                data["git_worktrees"].append(row)
        data["local_branches"].extend({**info, **row} for row in branches if row["branch"] not in checked_out)
    return data, managed


def git_checks(git, row):
    try:
        base = git.resolve_base(row["branch"])
        content = git.content(row["head"], base)
    except GitError as error:
        base = None
        content = result(UNREADABLE, str(error))
    checks = {"content": content, "pushed": git.pushed(row["head"], row["upstream"])}
    return base, checks


def process_check(runner, path, allowed=()):
    from cleanup_checks import lsof_processes

    processes = lsof_processes(runner)
    if processes is None:
        return result(UNREADABLE, "working directories could not be read")
    root = os.path.realpath(path)
    running = [pid for pid, cwd in processes if pid not in allowed and inside(cwd, root)]
    return result(FAIL if running else PASS, sorted(set(running)))


def inside(path, root):
    resolved = os.path.realpath(path)
    return resolved == root or resolved.startswith(root + os.sep)


def checkout_matches(git, row):
    code, ref, _ = git.command("symbolic-ref", "-q", "HEAD")
    if code not in (0, 1):
        raise GitError(f"git symbolic-ref exited {code}")
    branch = overview.branch_name(ref.strip()) if code == 0 else None
    if branch != row["branch"] or git.oid("HEAD") != row["head"]:
        raise GitError("the worktree checkout changed")


def ignored_check(runner, path):
    from cleanup_checks import status_checks
    from orca_cleanup_run import REGENERABLE

    status, ignored = status_checks(runner, path)
    paths = [item for item in ignored if not any(fnmatch.fnmatchcase(Path(item.strip('"').rstrip("/")).name, pattern)
                                                for pattern in REGENERABLE)]
    return {"status_clean": status, "ignored": result(FAIL if paths else PASS, paths)}


def classify(checks):
    failed = {name for name, check in checks.items() if check["status"] == FAIL}
    if failed - {"content", "pushed", "ignored", "unlocked"}:
        return "keep"
    if "content" in failed and checks["pushed"]["status"] in (FAIL, NOT_APPLICABLE):
        return "keep"
    if "pushed" in failed:
        return "keep"
    if failed or any(check["status"] == UNREADABLE for check in checks.values()):
        return "ask"
    return "remove"


def selector(kind, row):
    return (kind, row["repo_path"], row.get("path") or row["branch"], row["head"] or "-")


def approval_resolves(kind, checks):
    blocked = {name for name, check in checks.items() if check["status"] in (FAIL, UNREADABLE)}
    if NOT_IN_ORCA in blocked and not (blocked := blocked - {NOT_IN_ORCA}):
        return True
    return (kind == "prunable_worktrees" and blocked == {"unlocked"}) or (
        blocked == {"content"} and checks["content"]["status"] == FAIL and checks["pushed"]["status"] == PASS
    )


class Cleanup:
    def __init__(self, runner, command, env, data, orca_unread=None):
        self.runner, self.command, self.env, self.data = runner, command, env, data
        self.orca_unread = orca_unread
        self.repos = {}

    def repository(self, path):
        if path not in self.repos:
            self.repos[path] = Repository(path, self.runner)
        return self.repos[path]

    def shells(self, row):
        from shell_cleanup import IDENTITY, Processes, local_read, screen_check, shown_terminal, terminal_check

        worktree_id = f"id:{row['worktree_id']}"
        listed = local_read(self.runner, self.command, "terminal", "list", "--worktree", worktree_id)
        if not listed or not overview.complete_list(listed, "terminals"):
            return result(UNREADABLE, "worktree terminals could not be read"), [], set()
        handles = [terminal.get("handle") for terminal in listed["terminals"]]
        if (any(not isinstance(handle, str) for handle in handles) or sorted(handles) != sorted(row["terminal_handles"])
                or len(handles) < row["live_terminals"]):
            return result(UNREADABLE, "worktree terminal listing changed"), [], set()
        if not handles:
            return result(PASS), [], set()
        memory = local_read(self.runner, self.command, "diagnostics", "memory")
        processes = Processes(self.runner, memory)
        identities, idle_pids = [], set()
        for handle in handles:
            shown = shown_terminal(self.runner, self.command, handle)
            failed = terminal_check(shown, handle, self.env)
            if failed is None:
                _, failed = screen_check(self.runner, self.command, handle)
            if failed is None:
                pid, attached = processes.attached(shown)
                failed = processes.check(pid, attached)
            if failed:
                return result(UNREADABLE if failed.endswith("unreadable") else FAIL, f"{handle}: {failed}"), [], set()
            identity = tuple(shown.get(key) for key in IDENTITY)
            if shown.get("worktreeId") != row["worktree_id"] or not all(identity):
                return result(UNREADABLE, f"{handle}: terminal identity changed"), [], set()
            identities.append(identity)
            idle_pids.add(pid)
        return result(PASS), identities, idle_pids

    def remove(self, git, kind, row, orca, shells):
        if kind == "prunable_worktrees":
            if not missing(row["path"]):
                raise GitError("the worktree path exists again")
            if row["locked"]:
                git.read("worktree", "unlock", "--", row["path"])
            try:
                if not missing(row["path"]):
                    raise GitError("the worktree path exists again")
                git.read("worktree", "remove", "--", row["path"])
            except (GitError, OSError):
                if row["locked"]:
                    reason = ["--reason", row["lock_reason"]] if row["lock_reason"] else []
                    git.read("worktree", "lock", *reason, "--", row["path"])
                raise
        elif kind == "local_branches":
            branch = row["branch"]
            if git.oid(f"refs/heads/{branch}") != row["head"]:
                raise GitError("the branch moved")
            git.read("branch", "-D", "--", branch)
        else:
            self.remove_worktree(git, row, orca, shells)

    def remove_worktree(self, git, row, orca, shells):
        from cleanup_checks import no_ports
        from shell_cleanup import close_approved

        path = row["path"]
        checkout = Repository(path, self.runner)
        checkout_matches(checkout, row)
        if orca is None:
            git.read("worktree", "remove", "--", path)
            return
        if os.path.realpath(path) != os.path.realpath(orca["path"]):
            raise GitError("workspace path changed")
        closed = close_approved(self.runner, self.command, shells, self.env)
        for handle, state in closed.items():
            if state["status"] != "closed":
                raise GitError(f"{handle}: {state['failed_check']}")
        terminal, _, _ = self.shells({**orca, "terminal_handles": [], "live_terminals": 0})
        ports = no_ports(self.runner, self.command, orca["worktree_id"])
        processes = process_check(self.runner, path)
        checks = {"idle_shells": terminal, "no_ports": ports, "no_processes": processes,
                  **ignored_check(self.runner, path)}
        for name, check in checks.items():
            if check["status"] != PASS:
                raise GitError(f"{name}: {check['value']}")
        checkout_matches(checkout, row)
        overview.read_result(self.runner, self.command,
                             ["worktree", "rm", "--worktree", f"id:{orca['worktree_id']}", "--delete-branch"])

    def inspect(self, kind, row, orca=None, *, approved=False):
        from cleanup_checks import no_ports

        git = self.repository(row["repo_path"])
        checks, shells = {}, []
        if kind == "prunable_worktrees":
            checks["unlocked"] = result(FAIL if row["locked"] else PASS, row["locked"])
        else:
            if kind != "local_branches":
                path = row["path"]
                checks.update(ignored_check(self.runner, path))
                if self.orca_unread:
                    checks[NOT_IN_ORCA] = result(UNREADABLE, self.orca_unread)
                checks["not_current"] = result(FAIL if inside(os.getcwd(), os.path.realpath(path)) else PASS)
                allowed = set()
                if orca is not None:
                    checks["no_children"] = result(FAIL if orca["child_count"] else PASS, orca["child_count"])
                    checks["idle_shells"], shells, allowed = self.shells(orca)
                    checks["no_ports"] = no_ports(self.runner, self.command, orca["worktree_id"])
                checks["no_processes"] = process_check(self.runner, path, allowed)
                checks["worktree_unlocked"] = result(FAIL if row["locked"] else PASS, row["locked"])
            base, content = git_checks(git, row)
            checks.update(content)
            if (base is not None and (kind == "local_branches" or orca is not None)
                    and base.ref == f"refs/remotes/{base.remote}/{row['branch']}"):
                checks["not_base_branch"] = result(FAIL, base.ref)
        decision = classify(checks)
        if decision == "remove" or (approved and decision == "ask" and approval_resolves(kind, checks)):
            try:
                self.remove(git, kind, row, orca, shells)
                decision = "removed"
            except (GitError, OSError, overview.OverviewError) as error:
                checks["remove"] = result(FAIL, str(error))
                decision = "keep"
        return {**row, "kind": kind, "decision": decision, "checks": checks, "selector": selector(kind, row)}

    def run(self, managed, repos, targets, approvals):
        selected = {os.path.realpath(path) for path in repos}
        paths = {os.path.realpath(path) for path in targets if os.path.isabs(path)}
        branches = set(targets) if selected else set()
        requested = {tuple(item) for item in approvals or ()}
        candidates = []
        for kind in INVENTORY_KEYS:
            candidates.extend((kind, row, None) for row in self.data[kind])
        for orca in self.data["worktrees_without_agent"]:
            path = orca.get("path")
            if not isinstance(path, str) or orca["is_main_worktree"] or orca.get("host_id") not in (None, "local"):
                continue
            row = managed.get(os.path.realpath(path))
            if row:
                candidates.append(("worktrees_without_agent", {**row, "worktree_id": orca["worktree_id"]}, orca))
        rows = []
        for kind, row, orca in candidates:
            key = selector(kind, row)
            if approvals and key not in requested:
                continue
            if targets and key[2] not in branches and (not row.get("path") or os.path.realpath(row["path"]) not in paths):
                continue
            if not selected or os.path.realpath(row["repo_path"]) in selected:
                rows.append(self.inspect(kind, row, orca, approved=key in requested))
                requested.discard(key)
        for key in sorted(requested):
            rows.append({"selector": key, "decision": "keep", "checks": {"identity": result(FAIL, "item changed or is missing")}})
        return rows
