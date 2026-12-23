"""Measure a path without following symlinks: size on disk, newest mtime, and risky entries inside."""

from __future__ import annotations

import fnmatch
import os
import stat
from dataclasses import dataclass

from data_clone import MIN_CLONE_BYTES, clone_of
from data_common import reason_of

BLOCK_BYTES = 512
CREDENTIAL_NAMES = frozenset({"auth.json", ".credentials.json"})
PROTECTED_NAMES = frozenset(
    {
        "config.toml",
        "settings.json",
        "settings.local.json",
        "history.jsonl",
        "session_index.jsonl",
        "installed_plugins.json",
        "known_marketplaces.json",
        "CLAUDE.md",
        "AGENTS.md",
        "memory",
        "memories",
        "agent-memory",
        "rules",
        "skills",
        "agents",
        "hooks.json",
        "jobs",
        "daemon",
        ".credentials.json",
        "auth.json",
    }
)
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
PACKAGE_MARKERS = (".claude-plugin", ".codex-plugin", os.path.join(".agents", "plugins", "marketplace.json"))
MAX_LISTED = 5


def is_state_or_credential(name: str) -> bool:
    return name in CREDENTIAL_NAMES or fnmatch.fnmatchcase(name, "*.sqlite*") or name.endswith(".db")


def is_protected_name(name: str) -> bool:
    return name in PROTECTED_NAMES or name.startswith("config.toml.") or is_state_or_credential(name)


def is_sidecar(name: str) -> bool:
    return name.endswith(SIDECAR_SUFFIXES)


def is_package_root(directory: str) -> bool:
    """A plugin or marketplace package ships configuration-like files as code."""
    return any(os.path.lexists(os.path.join(directory, marker)) for marker in PACKAGE_MARKERS)


@dataclass(frozen=True)
class Measure:
    path: str
    present: bool
    is_symlink: bool = False
    identity: tuple[int, int] = (0, 0)
    blocks: int = 0
    linked: tuple[tuple[tuple[int, int], int, int, int], ...] = ()
    clones: tuple[tuple[tuple[int, int], int], ...] = ()
    clones_private: int = 0
    newest_ns: int = 0
    unreadable: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    worktrees: tuple[str, ...] = ()
    error: str = ""


class Walk:
    def __init__(self) -> None:
        self.blocks = 0
        self.linked: dict[tuple[int, int], tuple[int, int, int]] = {}
        self.clones: dict[tuple[int, int], int] = {}
        self.clones_private = 0
        self.newest = 0
        self.unreadable: list[str] = []
        self.protected: list[str] = []
        self.worktrees: list[str] = []

    def record(self, info: os.stat_result, path: str) -> None:
        self.newest = max(self.newest, info.st_mtime_ns)
        blocks = info.st_blocks * BLOCK_BYTES
        if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
            key = (info.st_dev, info.st_ino)
            seen = self.linked[key][2] if key in self.linked else 0
            self.linked[key] = (blocks, info.st_nlink, seen + 1)
        elif not self.record_clone(info, path, blocks):
            self.blocks += blocks

    def record_clone(self, info: os.stat_result, path: str, blocks: int) -> bool:
        if blocks < MIN_CLONE_BYTES or not stat.S_ISREG(info.st_mode):
            return False
        found = clone_of(path)
        if found is None or found[1] >= blocks:
            return False
        key = (info.st_dev, found[0])
        self.clones[key] = max(blocks, self.clones.get(key, 0))
        self.clones_private += max(found[1], 0)
        return True

    def visit(self, entry: os.DirEntry[str], directory: str, shipped: bool, stack: list[tuple[str, bool]]) -> None:
        if entry.name == ".git" and directory not in self.worktrees:
            self.worktrees.append(directory)
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as error:
            self.unreadable.append(f"{entry.path}: {reason_of(error)}")
            return
        self.record(info, entry.path)
        if is_state_or_credential(entry.name) or (not shipped and is_protected_name(entry.name)):
            self.protected.append(entry.path)
        if stat.S_ISDIR(info.st_mode):
            stack.append((entry.path, shipped))

    def descend(self, top: str, shipped: bool) -> None:
        stack = [(top, shipped)]
        while stack:
            directory, shipped = stack.pop()
            shipped = shipped or is_package_root(directory)
            try:
                with os.scandir(directory) as scanned:
                    entries = list(scanned)
            except OSError as error:
                self.unreadable.append(f"{directory}: {reason_of(error)}")
                continue
            for entry in entries:
                self.visit(entry, directory, shipped, stack)


def measure(path: str, shipped: bool = False) -> Measure:
    try:
        root = os.lstat(path)
    except OSError as error:
        return Measure(path, False, error=reason_of(error))
    walk = Walk()
    walk.record(root, path)
    if stat.S_ISDIR(root.st_mode):
        walk.descend(path, shipped)
    return Measure(
        path=path,
        present=True,
        is_symlink=stat.S_ISLNK(root.st_mode),
        identity=(root.st_dev, root.st_ino),
        blocks=walk.blocks,
        linked=tuple((key, *value) for key, value in walk.linked.items()),
        clones=tuple(walk.clones.items()),
        clones_private=walk.clones_private,
        newest_ns=walk.newest,
        unreadable=tuple(walk.unreadable[:MAX_LISTED]),
        protected=tuple(walk.protected[:MAX_LISTED]),
        worktrees=tuple(walk.worktrees),
    )


def total_size(measures: tuple[Measure, ...] | list[Measure]) -> int:
    """Count each group of APFS clones once; the freed space is smaller when a clone outside the paths remains."""
    clones: dict[tuple[int, int], int] = {}
    for item in measures:
        for key, blocks in item.clones:
            clones[key] = max(blocks, clones.get(key, 0))
    return exclusive_size(measures) + sum(clones.values())


def least_size(measures: tuple[Measure, ...] | list[Measure]) -> int:
    """Count only the blocks no clone shares, which deleting the paths frees in every case."""
    return exclusive_size(measures) + sum(item.clones_private for item in measures)


def exclusive_size(measures: tuple[Measure, ...] | list[Measure]) -> int:
    """Count a hard-linked file once, and only when every one of its links lies inside the measured paths."""
    linked: dict[tuple[int, int], tuple[int, int, int]] = {}
    total = 0
    for item in measures:
        total += item.blocks
        for key, blocks, links, seen in item.linked:
            earlier = linked[key][2] if key in linked else 0
            linked[key] = (blocks, links, earlier + seen)
    return total + sum(blocks for blocks, links, seen in linked.values() if seen >= links)
