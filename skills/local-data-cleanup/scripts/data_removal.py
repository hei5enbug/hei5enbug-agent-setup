"""Delete: re-check the selected items, remove their members, and verify what must stay unchanged."""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass
from typing import Any

from data_backup import digest, is_regular, known_records, locate
from data_common import Context, InputError, reason, real, reason_of, within
from data_git import GitProbe
from data_recheck import recheck, record_parts
from data_records import KIND as RECORDS_KIND, files_under
from data_measure import BLOCK_BYTES, is_protected_name, is_sidecar, measure, total_size
from data_system import Snapshot, take_snapshot

SCAN_DEPTH = 2


class RemovalError(Exception):
    """A member cannot be removed safely."""


@dataclass(frozen=True)
class Baseline:
    links: dict[str, str]
    protected: tuple[str, ...]


def parse_selection(values: list[str]) -> list[int]:
    chosen: list[int] = []
    for value in values:
        for part in value.split(","):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit():
                raise InputError(f"invalid item number {part!r}")
            if int(part) not in chosen:
                chosen.append(int(part))
    return chosen


def select_items(plan: dict[str, Any], chosen: list[int]) -> list[dict[str, Any]]:
    by_id = {item["id"]: item for item in plan["items"]}
    refused = [
        f"{number} ({by_id[number]['verdict']})" if number in by_id else f"{number} (unknown)" for number in chosen
        if number not in by_id or by_id[number]["verdict"] != "offer"
    ]
    if refused:
        raise InputError("nothing was deleted; these ids are not offered: " + ", ".join(refused))
    return [by_id[number] for number in chosen]


def scan_protected(base: str, depth: int = SCAN_DEPTH) -> list[str]:
    found: list[str] = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return found
    for name in names:
        path = os.path.join(base, name)
        if is_protected_name(name) and not is_sidecar(name):
            found.append(path)
        elif depth > 1 and os.path.isdir(path) and not os.path.islink(path):
            found += scan_protected(path, depth - 1)
    return found


def take_baseline(ctx: Context, snap: Snapshot, plan: dict[str, Any]) -> Baseline:
    protected = list(ctx.protect)
    for item in plan["items"]:
        if item["verdict"] == "protected":
            protected += item["paths"]
    for base in (ctx.claude_dir, ctx.codex_dir):
        protected += scan_protected(base) if os.path.isdir(base) else []
    for entries in snap.installed.plugins.values():
        protected += [entry["installPath"] for entry in entries]
    existing = [path for path in dict.fromkeys(protected) if os.path.lexists(path) and not is_sidecar(path)]
    return Baseline({info.link: info.target for info in snap.links}, tuple(existing))


def prepare_folders(top: str) -> None:
    root_info, root_real = os.lstat(top), real(top)
    stack = [top]
    while stack:
        folder = stack.pop()
        info = os.lstat(folder)
        if not stat.S_ISDIR(info.st_mode):
            continue
        if info.st_dev != root_info.st_dev or not within(real(folder), root_real):
            raise RemovalError(f"{folder} crosses a mount point or leaves the item")
        if stat.S_IMODE(info.st_mode) & stat.S_IRWXU != stat.S_IRWXU:
            os.chmod(folder, stat.S_IMODE(info.st_mode) | stat.S_IRWXU)
        stack += [os.path.join(folder, name) for name in os.listdir(folder)]


def remove_member(path: str) -> None:
    info = os.lstat(path)
    if stat.S_ISDIR(info.st_mode):
        prepare_folders(path)
        shutil.rmtree(path)
    else:
        os.unlink(path)


def remove_item(item: dict[str, Any]) -> tuple[int, str | None]:
    """Remove every member; return the size measured just before and a failure reason."""
    freed = total_size([measure(path) for path in item["paths"]])
    for path in item["paths"]:
        try:
            remove_member(path)
        except (OSError, RemovalError, shutil.Error) as error:
            detail = reason_of(error) if isinstance(error, OSError) else str(error)
            return freed, f"{path}: {detail}"
    return freed, None


def verify(baseline: Baseline, ctx: Context) -> dict[str, Any]:
    details: list[str] = []
    links_ok = protected_ok = True
    for link, target in baseline.links.items():
        now = os.readlink(link) if os.path.islink(link) else None
        if now != target:
            links_ok = False
            details.append(f"link {ctx.display(link)} changed from {target} to {now}")
    for path in baseline.protected:
        if not os.path.lexists(path):
            protected_ok = False
            details.append(f"protected path {ctx.display(path)} no longer exists")
    return {"links_unchanged": links_ok, "protected_unchanged": protected_ok, "details": details}


def file_stamp(path: str) -> tuple[int, int, int]:
    info = os.lstat(path)
    return info.st_ino, info.st_size, info.st_mtime_ns


def verified_stamps(
    ctx: Context, known: dict[tuple[str, str], str], paths: tuple[str, ...]
) -> tuple[dict[str, tuple[int, int, int]], str | None]:
    """Return the state of each file when the backup held its content, or the first file the backup does not hold."""
    stamps: dict[str, tuple[int, int, int]] = {}
    for path in paths:
        files = files_under(path)
        if files is None:
            return {}, path
        for file in files:
            if not is_regular(file):
                return {}, file
            stamps[file] = file_stamp(file)
            if known.get(locate(ctx, file)) != digest(file):
                return {}, file
    return stamps, None


def remove_empty_folders(paths: list[str]) -> None:
    for path in paths:
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        for current, _, _ in os.walk(path, topdown=False):
            if not os.listdir(current):
                os.rmdir(current)


def remove_files(stamps: dict[str, tuple[int, int, int]]) -> tuple[list[str], int, str | None]:
    """Unlink each file that is still in its verified state; stop at the first one that is not."""
    removed: list[str] = []
    freed = 0
    for file, stamp in stamps.items():
        try:
            if file_stamp(file) != stamp:
                return removed, freed, file
            freed += os.lstat(file).st_blocks * BLOCK_BYTES
            os.unlink(file)
        except OSError:
            return removed, freed, file
        removed.append(file)
    return removed, freed, None


def process_records(
    ctx: Context, snap: Snapshot, git: GitProbe, item: dict[str, Any], report: dict[str, list], backup: dict[str, Any]
) -> None:
    known, removed, freed = known_records(backup), [], 0
    for paths, problems in record_parts(ctx, snap, git, item):
        if not problems:
            stamps, unheld = verified_stamps(ctx, known, paths)
            if unheld is None:
                gone, size, unheld = remove_files(stamps)
                removed, freed = removed + gone, freed + size
            if unheld:
                detail = f"the verified backup does not hold the current content of {ctx.display(unheld)}"
                problems = [reason("backup", detail)]
        if problems:
            report["skipped"].append({"id": item["id"], "display": ctx.display_group(paths), "reasons": problems})
    remove_empty_folders(item["paths"])
    if removed:
        report["deleted"].append(
            {"id": item["id"], "display": item["display"], "paths": removed, "freed": freed, "gone": True}
        )


def require_verified(items: list[dict[str, Any]], backup: dict[str, Any] | None) -> None:
    if any(item["kind"] == RECORDS_KIND for item in items) and not (backup and backup.get("verified_at")):
        raise InputError("nothing was deleted; old session records need --backup with a verified backup")


def process_item(
    ctx: Context, snap: Snapshot, git: GitProbe, item: dict[str, Any], report: dict[str, list]
) -> None:
    problems = recheck(ctx, snap, git, item)
    if problems:
        report["skipped"].append({"id": item["id"], "display": item["display"], "reasons": problems})
        return
    freed, failure = remove_item(item)
    gone = all(not os.path.lexists(path) for path in item["paths"])
    failure = failure or (None if gone else "a member still exists after removal")
    report["deleted"].append(
        {"id": item["id"], "display": item["display"], "paths": item["paths"], "freed": freed, "gone": gone}
    )
    if failure:
        report["failed"].append({"id": item["id"], "display": item["display"], "reason": failure})


def run_delete(
    plan: dict[str, Any], chosen: list[int], backup: dict[str, Any] | None = None
) -> tuple[dict[str, Any], int]:
    if not chosen:
        note = "nothing selected; nothing was deleted"
        return {"command": "delete", "selected": [], "deleted": [], "note": note}, 0
    items = select_items(plan, chosen)
    require_verified(items, backup)
    ctx = Context.from_config(plan["config"])
    snap, git = take_snapshot(ctx), GitProbe()
    baseline = take_baseline(ctx, snap, plan)
    report: dict[str, list] = {"deleted": [], "skipped": [], "failed": []}
    for item in items:
        if item["kind"] == RECORDS_KIND and backup:
            process_records(ctx, snap, git, item, report, backup)
        else:
            process_item(ctx, snap, git, item, report)
    verification = verify(baseline, ctx)
    freed_total = sum(entry["freed"] for entry in report["deleted"] if entry["gone"])
    output = {"command": "delete", "selected": chosen, **report, "freed_total": freed_total, "verification": verification}
    clean = not report["skipped"] and not report["failed"]
    ok = clean and verification["links_unchanged"] and verification["protected_unchanged"]
    return output, 0 if ok else 1
