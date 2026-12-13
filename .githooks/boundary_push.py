"""Scan the commits and tags a `git push` command sends, starting from the refs the command names."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import boundary_git

if TYPE_CHECKING:
    from boundary_shell import Target

UNRESOLVED = re.compile(r"[$`]")
TAG_KEYWORD = "tag"
BRANCH_FLAGS = ("--all", "--branches")
SINGLE_BRANCH_DEFAULTS = frozenset({"simple", "current", "upstream", "tracking", "nothing"})
PRE_PUSH_DEFER_BYTES = 1_000_000


@dataclass(frozen=True)
class PushContext:
    """What a push scan needs beyond the command: where it goes, how to expand a word, and which repositories are protected."""

    destination: str | None
    expand: Callable[[str], str]
    is_protected: Callable[[str], bool]


def _refspecs(target: Target) -> list[str]:
    specs: list[str] = []
    words = list(target.positionals[1:])
    while words:
        word = words.pop(0)
        if word == TAG_KEYWORD and words:
            specs.append(f"refs/tags/{words.pop(0)}")
        else:
            specs.append(word)
    return specs


def _resolve(top: Path, source: str) -> str | None:
    if source.startswith("-"):
        return None
    return boundary_git.try_git(top, "rev-parse", "--verify", "-q", f"{source}^{{commit}}")


def sends_other_branches(where: Path | str, destination: str | None, config: tuple[str, ...]) -> bool:
    """Whether a push that names no ref may send more than the current branch: push.default=matching, or a
    remote.<name>.push refspec for the destination remote."""
    mode = boundary_git.git_lines(where, "config", "--get", "push.default", config=config)
    if mode and mode[-1] not in SINGLE_BRANCH_DEFAULTS:
        return True
    key = f"remote.{destination}.push"
    return bool(destination and boundary_git.git_lines(where, "config", "--get-all", key, config=config))


def pushed_revisions(
    target: Target, top: Path, expand: Callable[[str], str], other_branches: bool = True
) -> tuple[list[str], list[str]]:
    """The `git rev-list` starting points and the unresolved push sources that widen them.

    A push that names no ref sends HEAD's branch, and every local branch when other_branches says its settings may
    send more. A ref that does not exist yet may be created by the same command, so it takes HEAD and every branch.
    """
    if target.has_option("-d", "--delete"):
        return [], []
    revisions: list[str] = []
    if target.has_option(*BRANCH_FLAGS):
        revisions.append("--branches")
    if target.has_option("--mirror"):
        revisions.append("--all")
    if target.has_option("--tags"):
        revisions.append("--tags")
    specs = _refspecs(target)
    missing: list[str] = []
    for spec in specs:
        text = expand(spec).removeprefix("+")
        if UNRESOLVED.search(text):
            raise boundary_git.CheckError(f"the ref {spec} the push sends holds a variable that cannot be resolved")
        source = text.split(":", 1)[0]
        if not source:
            continue
        resolved = f"--glob={source}" if "*" in source else _resolve(top, source)
        if resolved is None:
            missing.append(source)
        elif resolved:
            revisions.append(resolved)
    explicit = target.has_option(*BRANCH_FLAGS, "--mirror", "--tags")
    implicit = not specs and (not explicit or target.has_option("--follow-tags"))
    if (missing or implicit) and boundary_git.has_head(top):
        revisions.append("HEAD")
    if missing or (implicit and other_branches):
        revisions.append("--branches")
    return revisions, missing


def already_pushed(where: Path | str, context: PushContext, target: Target) -> list[str]:
    """Revision arguments that leave out the remote-tracking refs of a configured destination remote that is protected."""
    name = context.destination
    config = target.git_config
    if not name or name not in boundary_git.git_lines(where, "remote", config=config):
        return []
    urls = [
        *boundary_git.git_lines(where, "remote", "get-url", "--all", "--push", name, config=config),
        *boundary_git.git_lines(where, "remote", "get-url", "--all", name, config=config),
    ]
    return ["--not", f"--remotes={name}"] if any(context.is_protected(url) for url in urls) else []


def _runtime_call(name: str, *args: int | tuple[str, ...]) -> None:
    """Tell the hook time limit which phase is running, when this process runs under it."""
    call = getattr(sys.modules.get("hook_runtime"), name, None)
    if call is not None:
        call(*args)


def pre_push_scans(top: Path, where: Path | str, target: Target) -> bool:
    """Whether Git will run this scanner's pre-push mode for the push, which has no time limit."""
    if target.has_option("--no-verify"):
        return False
    found = boundary_git.git_lines(where, "rev-parse", "--git-path", "hooks", config=target.git_config)
    if not found:
        return False
    hook = Path(found[-1]) if Path(found[-1]).is_absolute() else top / found[-1]
    hook = hook / "pre-push"
    try:
        text = hook.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return os.access(hook, os.X_OK) and "public_boundary.py" in text and "pre-push" in text


def push_findings(target: Target, top: Path, where: Path | str, words, context: PushContext) -> list[str]:
    findings: list[str] = []
    other_branches = sends_other_branches(where, context.destination, target.git_config)
    revisions, missing = pushed_revisions(target, top, context.expand, other_branches)
    if revisions:
        missing_refs = tuple(dict.fromkeys(
            "<redacted>" if boundary_git.message_findings("push ref", ref, words) else ref for ref in missing
        ))
        scanned = revisions + already_pushed(where, context, target)
        scope = boundary_git.range_scope(top, scanned)
        if scope.size <= PRE_PUSH_DEFER_BYTES or not pre_push_scans(top, where, target):
            _runtime_call("push_scan_started", len(scope.shas), scope.size, missing_refs)
            try:
                findings.extend(boundary_git.range_findings(top, scanned, words, scope))
            except Exception:
                _runtime_call("push_scan_ended")
                raise
            _runtime_call("push_scan_ended")
    tags = boundary_git.local_tags(top)
    if target.has_option("--tags", "--follow-tags"):
        names = list(tags)
    else:
        names = [re.sub(r"^\+|:.*$", "", spec).removeprefix("refs/tags/") for spec in _refspecs(target)]
    for name in dict.fromkeys(names):
        if name in tags:
            findings.extend(boundary_git.tag_findings(top, name, tags[name], words))
    return findings
