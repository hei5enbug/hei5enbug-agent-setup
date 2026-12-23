"""Sizes of the large folders on the Mac that no rule covers, for a report that never offers them."""

from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

from data_common import Context, reason, reason_of, within
from data_kinds import entries_of, folders_of, is_folder
from data_measure import BLOCK_BYTES, Measure
from data_model import Member

DU_WORKERS = 6
DU_TIMEOUT = 900
DOCKER_CONTAINER = "com.docker.docker"
DESCEND_SHARE = 0.5
TRASH = ".Trash"


def disk_bytes(path: str) -> int:
    try:
        return os.lstat(path).st_blocks * BLOCK_BYTES
    except OSError:
        return 0


def measured_folders(home: str) -> list[str]:
    """Return the folders two levels below home, leaving out other apps' containers except Docker's."""
    library = os.path.join(home, "Library")
    containers = os.path.join(library, "Containers")
    left_out = {containers, os.path.join(library, "Group Containers")}
    found = [inner for top in folders_of(home) for inner in folders_of(top) if inner not in left_out]
    docker = os.path.join(containers, DOCKER_CONTAINER)
    return [*found, docker] if is_folder(docker) else found


def run_du(folder: str) -> tuple[dict[str, int], bool]:
    command = ["du", "-xk", "-d", "1", folder]
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=DU_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return {}, False
    rows = (line.split("\t", 1) for line in done.stdout.splitlines() if "\t" in line)
    return {path: int(size) * 1024 for size, path in rows if size.strip().isdigit()}, done.returncode == 0


def folder_sizes(home: str) -> tuple[dict[str, int], str]:
    sizes: dict[str, int] = {}
    complete = True
    folders = measured_folders(home)
    with ThreadPoolExecutor(max_workers=DU_WORKERS) as pool:
        for found, readable in pool.map(run_du, folders):
            sizes.update(found)
            complete = complete and readable
    for top in folders_of(home):
        inner = [sizes.get(folder, 0) for folder in folders if within(folder, top)]
        files = [disk_bytes(os.path.join(top, name)) for name in entries_of(top) if not is_folder(os.path.join(top, name))]
        sizes[top] = sum(inner) + sum(files)
    containers = os.path.join(home, "Library", "Containers")
    docker = sizes.get(os.path.join(containers, DOCKER_CONTAINER), 0)
    sizes = {**sizes, containers: docker} if docker else sizes
    return sizes, "" if complete else "some folders could not be read, so their size is missing or too small"


def holds_separate_folders(path: str, inner: list[str], sizes: dict[str, int], home: str) -> bool:
    """Return whether the large folders inside say more than the folder itself."""
    top = os.path.relpath(path, home).split(os.sep)[0]
    leaf = top == TRASH or os.path.basename(path) == DOCKER_CONTAINER
    if leaf or not inner or sum(sizes[child] for child in inner) < sizes[path] * DESCEND_SHARE:
        return False
    return len(inner) > 1 or top == "Library" or top.startswith(".")


def large_folders(sizes: dict[str, int], home: str, minimum: int) -> list[str]:
    children: dict[str, list[str]] = {}
    for path, size in sizes.items():
        if size >= minimum and path != home:
            children.setdefault(os.path.dirname(path), []).append(path)
    found: list[str] = []
    stack = list(children.get(home, []))
    while stack:
        path = stack.pop()
        inner = children.get(path, [])
        if holds_separate_folders(path, inner, sizes, home):
            stack += inner
        else:
            found.append(path)
    return found


def report_members(ctx: Context, known: list[Member]) -> tuple[list[Member], str]:
    sizes, problem = folder_sizes(ctx.home)
    labels = [member.label or member.paths[0] for member in known]
    detail = "reported for its size only; du counts APFS clones more than once"
    members = []
    for path in large_folders(sizes, ctx.home, ctx.large_min):
        if any(within(path, label) for label in labels):
            continue
        try:
            info = os.lstat(path)
        except OSError as error:
            problem = problem or f"{ctx.display(path)}: {reason_of(error)}"
            continue
        measured = Measure(path, True, identity=(info.st_dev, info.st_ino), blocks=sizes[path], newest_ns=info.st_mtime_ns)
        members.append(Member("large-folder", "mac", (path,), (reason("kind", detail),), full_checks=False, measures=(measured,)))
    return members, problem
