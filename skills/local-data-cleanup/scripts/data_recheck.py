"""Repeat the checks of selected items, for session records one record at a time."""

from __future__ import annotations

import os
from typing import Any, Iterator

from data_common import Context, reason
from data_git import GitProbe
from data_records import claude_member, codex_member, cutoff_ns, files_under
from data_survey import discover, evaluate_member
from data_system import Snapshot


def recheck(ctx: Context, snap: Snapshot, git: GitProbe, item: dict[str, Any]) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    for path, identity in zip(item["paths"], item["identity"]):
        try:
            info = os.lstat(path)
        except OSError:
            found.append(reason("identity", f"{ctx.display(path)} no longer exists"))
            continue
        if [info.st_dev, info.st_ino] != identity:
            found.append(reason("identity", f"{ctx.display(path)} was replaced after the survey"))
    if found:
        return found
    members, _ = discover(ctx, snap, frozenset(item["paths"]))
    members = [m for m in members if m.kind == item["kind"] and m.host == item["host"]]
    covered = {path for member in members for path in member.paths}
    for path in item["paths"]:
        if path not in covered:
            found.append(reason("kind", f"{ctx.display(path)} no longer matches the rule that made it a candidate"))
    for member in members:
        result = evaluate_member(ctx, snap, git, member)
        if result.verdict != "candidate":
            found += list(result.reasons)
    return list({(r["check"], r["detail"]): r for r in found}.values())


def record_paths(item: dict[str, Any]) -> Iterator[tuple[str, ...]]:
    """Yield each Claude Code record with its companion folder, and each Codex file on its own."""
    if item["host"] == "codex":
        for path in item["paths"]:
            yield from ((file,) for file in files_under(path) or [path])
        return
    chosen = set(item["paths"])
    for path in item["paths"]:
        companion, extension = os.path.splitext(path)
        if extension == ".jsonl":
            yield (path, companion) if os.path.lexists(companion) else (path,)
        elif path + ".jsonl" not in chosen:
            yield (path,)


def record_parts(
    ctx: Context, snap: Snapshot, git: GitProbe, item: dict[str, Any]
) -> Iterator[tuple[tuple[str, ...], list[dict[str, str]]]]:
    """Yield the paths of each record with the reasons it must stay."""
    cutoff = cutoff_ns(ctx, snap)
    for paths in record_paths(item):
        if not os.path.lexists(paths[0]):
            yield paths, [reason("identity", f"{ctx.display(paths[0])} no longer exists")]
            continue
        found = codex_member(ctx, snap, paths[0], "", cutoff) if item["host"] == "codex" else claude_member(snap, paths, "", cutoff)
        if found is None:
            yield paths, [reason("recent", f"{ctx.display(paths[0])} changed after the survey")]
        else:
            yield paths, list(evaluate_member(ctx, snap, git, found).reasons)
