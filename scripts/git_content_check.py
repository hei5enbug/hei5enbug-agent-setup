"""Resolve a fetched Git base and prove that it already contains a revision's changes."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PASS, FAIL, UNREADABLE, NOT_APPLICABLE = "pass", "fail", "unreadable", "not_applicable"
DIFF_OPTIONS = ("--binary", "--full-index", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")


class GitError(Exception):
    pass


def run(argv, *, input_text=None):
    try:
        process = subprocess.run(argv, input=input_text, capture_output=True, encoding="utf-8",
                                 errors="surrogateescape", timeout=60, check=False,
                                 stdin=subprocess.DEVNULL if input_text is None else None)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, "", str(error)
    return process.returncode, process.stdout, process.stderr


def result(status, value=None):
    return {"status": status, "value": value}


@dataclass(frozen=True)
class Base:
    remote: str
    ref: str
    oid: str
    pr_state: str | None


def hosting_repo(url):
    if "://" in url:
        try:
            parsed = urlsplit(url)
        except ValueError:
            return None
        host, path = parsed.hostname, parsed.path
    else:
        match = re.fullmatch(r"(?:[^@/:]+@)?([a-zA-Z0-9.-]+):(/?[^:]+)", url)
        if not match:
            return None
        host, path = match.groups()
    path = path.strip("/").removesuffix(".git")
    if host and re.fullmatch(r"[\w.-]+/[\w.-]+", path):
        return f"{host}/{path}"
    return None


def repository_identity(url, base):
    """Name the repository behind a remote URL so HTTPS and SSH forms of one repository compare equal."""
    hosted = hosting_repo(url)
    if hosted:
        return hosted.lower()
    try:
        if "://" in url:
            parsed = urlsplit(url)
            where = f"{(parsed.hostname or '').lower()}/{parsed.path.strip('/')}"
        else:
            scp = re.fullmatch(r"(?:[^@/:]+@)?([a-zA-Z0-9.-]+):(/?[^:]+)", url)
            where = (f"{scp[1].lower()}/{scp[2].strip('/')}" if scp
                     else os.path.realpath(os.path.join(base, url)))
    except ValueError:
        where = url
    return where.removesuffix(".git")


class Repository:
    """Reuse one fetch and one remote default lookup per remote for the lifetime of a scan."""

    def __init__(self, path: str | Path, runner=run):
        self.path = str(path)
        self.runner = runner
        self.fetched = {}
        self.defaults = {}
        self.base_patches = {}

    def command(self, *args, input_text=None):
        argv = ["git", "--no-optional-locks", "--literal-pathspecs", "-C", self.path, *args]
        if input_text is not None:
            return self.runner(argv, input_text=input_text)
        return self.runner(argv)

    def read(self, *args, input_text=None):
        code, out, _ = self.command(*args, input_text=input_text)
        if code:
            raise GitError(f"git {args[0]} exited {code}")
        return out

    def oid(self, ref):
        return self.read("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()

    def fetch(self, remote):
        if remote not in self.fetched:
            self.fetched[remote], _, _ = self.command("fetch", "--prune", "--no-tags", "--", remote)
        if self.fetched[remote]:
            raise GitError(f"git fetch {remote} exited {self.fetched[remote]}")

    def default_branch(self, remote):
        if remote not in self.defaults:
            out = self.read("ls-remote", "--symref", "--", remote, "HEAD")
            self.defaults[remote] = next((line.removeprefix("ref: refs/heads/").split("\t", 1)[0]
                                          for line in out.splitlines()
                                          if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD")), None)
        if not self.defaults[remote]:
            raise GitError(f"could not resolve the default branch of {remote}")
        return self.defaults[remote]

    def remote_url(self, remote):
        return self.read("remote", "get-url", "--", remote).strip()

    def fork_pair(self, remotes):
        """Return the fork's URL when `origin` and `upstream` name different repositories, else None."""
        if "origin" not in remotes or "upstream" not in remotes:
            return None
        fork = self.remote_url("origin")
        if repository_identity(fork, self.path) == repository_identity(self.remote_url("upstream"), self.path):
            return None
        return fork

    def pull_request(self, branch, remote, owner=None):
        """Look the branch's PR up in `remote`'s repository, by `owner:branch` when the branch lives in a fork."""
        if not branch:
            return {}
        repo = hosting_repo(self.remote_url(remote))
        if repo is None:
            return {}
        head = branch
        if owner is not None:
            head = f"{owner}:{branch}"
        code, out, _ = self.runner(["gh", "pr", "view", "--repo", repo, "--json", "baseRefName,state", "--", head])
        if code:
            return {}
        try:
            pr = json.loads(out)
        except ValueError:
            return {}
        return pr if isinstance(pr, dict) else {}

    def resolve_fork_base(self, branch, fork_url) -> Base:
        """In a fork clone, take the base from `upstream` only and never fall back to the fork."""
        self.fetch("upstream")
        fork = hosting_repo(fork_url)
        owner = fork.split("/")[1] if fork else None
        pr = self.pull_request(branch, "upstream", owner) if owner else {}
        target = pr.get("baseRefName") or self.default_branch("upstream")
        ref = f"refs/remotes/upstream/{target}"
        return Base("upstream", ref, self.oid(ref), pr.get("state"))

    def resolve_base(self, branch: str | None = None) -> Base:
        """Return the PR target or remote default. Raise GitError when Git cannot resolve it."""
        remotes = self.read("remote").splitlines()
        fork_url = self.fork_pair(remotes)
        if fork_url is not None:
            return self.resolve_fork_base(branch, fork_url)
        remote = "origin" if "origin" in remotes else remotes[0] if len(remotes) == 1 else None
        if branch:
            code, configured, _ = self.command("config", "--get", f"branch.{branch}.remote")
            if code not in (0, 1):
                raise GitError(f"git config exited {code}")
            if configured.strip() in remotes:
                remote = configured.strip()
        if remote is None:
            raise GitError("could not select a remote")
        self.fetch(remote)
        pr = self.pull_request(branch, remote)
        target = pr.get("baseRefName") or self.default_branch(remote)
        ref = f"refs/remotes/{remote}/{target}"
        return Base(remote, ref, self.oid(ref), pr.get("state"))

    def pushed(self, head, upstream):
        """Return the push check independently of whether the base has the content."""
        try:
            if not upstream:
                return result(NOT_APPLICABLE, "no upstream")
            if upstream.startswith("refs/remotes/"):
                remotes = self.read("remote").splitlines()
                matches = [remote for remote in remotes if upstream.startswith(f"refs/remotes/{remote}/")]
                if not matches:
                    return result(NOT_APPLICABLE, "upstream remote is gone")
                self.fetch(max(matches, key=len))
            elif upstream.startswith("refs/heads/"):
                return result(NOT_APPLICABLE, "upstream is local")
            code, _, _ = self.command("show-ref", "--verify", "--quiet", "--", upstream)
            if code == 1:
                return result(NOT_APPLICABLE, "upstream branch is gone")
            if code:
                raise GitError(f"git show-ref exited {code}")
            count = int(self.read("rev-list", "--count", f"{self.oid(upstream)}..{self.oid(head)}"))
            return result(PASS if count == 0 else FAIL, count)
        except (GitError, ValueError) as error:
            return result(UNREADABLE, str(error))

    def content(self, head, base: Base):
        """Return pass for ancestry, equivalent commits, or a matching whole-branch patch."""
        try:
            head = self.oid(head)
            code, _, _ = self.command("merge-base", "--is-ancestor", head, base.oid)
            if code == 0:
                return result(PASS, {"base": base.ref, "commit": base.oid, "method": "ancestor"})
            if code != 1:
                raise GitError(f"git merge-base exited {code}")

            cherry = self.read("cherry", base.oid, head).splitlines()
            if cherry and all(line.startswith("- ") for line in cherry):
                # Git cherry excludes merges. A merge can carry changes of its own.
                commits = self.read("rev-list", f"{base.oid}..{head}").splitlines()
                if {line[2:] for line in cherry} == set(commits):
                    return result(PASS, {"base": base.ref, "commit": base.oid, "method": "cherry"})

            fork = self.read("merge-base", base.oid, head).strip()
            changes = self.read("diff", *DIFF_OPTIONS, fork, head, "--")
            patch = self.read("patch-id", "--stable", input_text=changes).split()
            if patch:
                commit = self.patches(fork, base.oid).get(patch[0])
                if commit:
                    return result(PASS, {"base": base.ref, "commit": commit, "method": "patch-id"})
            return result(FAIL, f"content not found in {base.ref}")
        except (GitError, ValueError) as error:
            return result(UNREADABLE, str(error))

    def patches(self, fork, base):
        key = (fork, base)
        if key not in self.base_patches:
            history = self.read("log", "--format=commit %H", "--no-notes", "--no-show-signature", "-p",
                                "--diff-merges=first-parent", *DIFF_OPTIONS, f"{fork}..{base}", "--")
            patches = self.read("patch-id", "--stable", input_text=history)
            self.base_patches[key] = dict(line.split() for line in patches.splitlines())
        return self.base_patches[key]

    def worktrees(self):
        rows = []
        for block in self.read("worktree", "list", "--porcelain", "-z").split("\0\0"):
            if not block:
                continue
            row = dict(field.partition(" ")[::2] for field in block.split("\0"))
            if not Path(row.get("worktree", "")).is_absolute():
                raise GitError("git worktree list gave an invalid path")
            rows.append(row)
        if not rows:
            raise GitError("git worktree list gave no main clone")
        return rows

    def branch_ref(self, branch):
        ref = f"refs/heads/{branch}"
        out = self.read("for-each-ref", "--format=%(refname)%00%(upstream)", "--", ref)
        for line in out.splitlines():
            name, separator, upstream = line.partition("\0")
            if not separator:
                raise GitError("git for-each-ref gave an invalid row")
            if name == ref:
                return ref, upstream
        return None

    def branch_birth(self, ref):
        records = self.read("reflog", "show", "--date=raw", "--format=%H %gD %gs", ref).splitlines()
        return records[-1] if records else None
