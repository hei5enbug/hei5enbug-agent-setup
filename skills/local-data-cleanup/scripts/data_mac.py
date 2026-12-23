"""Discovery for the whole Mac: build output and caches a rule proves regenerable, and large folders to report."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache

from data_common import Context, parse_version, reason, within
from data_git import ignored_and_untracked
from data_kinds import Only, entries_of, folders_of, is_folder, wanted
from data_large import report_members
from data_model import Member
from data_system import Snapshot

SEARCH_DEPTH = 8
SKIPPED_FOLDERS = frozenset({".git", "node_modules", ".venv", "site-packages"})
SKIPPED_HOME_FOLDERS = frozenset(
    {
        "Library", ".Trash", ".android", ".asdf", ".bun", ".cache", ".cargo", ".claude", ".codex", ".docker", ".gradle",
        ".local", ".m2", ".npm", ".rustup",
    }
)
CARGO_TAG = "CACHEDIR.TAG"
CARGO_TAG_TEXT = "created by cargo"
CARGO_KEPT = frozenset({"bundle", "cargo-timings"})
TOOLCHAIN_FILES = ("rust-toolchain.toml", "rust-toolchain")
TOOLCHAIN_NAME = re.compile(r"(?:\d+\.\d+(?:\.\d+)?|nightly|beta)(?:-\d{4}-\d{2}-\d{2})?-[a-z0-9_]+-.+")
IDE_VERSION = re.compile(r"([A-Za-z]+)(\d{4}\.\d+)")
IDE_CACHES = (
    "caches", "jcef_cache", "full-line", "kotlin-dist-for-ide", "semantic-search", "icon-cache-v1.db", "splash",
    "python_stubs", "gmaven.index",
)


@dataclass(frozen=True)
class Projects:
    targets: tuple[str, ...]
    channels: frozenset[str]


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def channel_of(path: str) -> str:
    text = read_text(path)
    try:
        toolchain = tomllib.loads(text).get("toolchain", {})
        return str(toolchain.get("channel", "")) if isinstance(toolchain, dict) else ""
    except tomllib.TOMLDecodeError:
        return text.strip().splitlines()[0].strip() if text.strip() else ""


def is_cargo_target(folder: str) -> bool:
    beside = os.path.join(os.path.dirname(folder), "Cargo.toml")
    return os.path.isfile(beside) and CARGO_TAG_TEXT in read_text(os.path.join(folder, CARGO_TAG))


def skipped(home: str, folder: str, name: str) -> bool:
    return name in SKIPPED_FOLDERS or (folder == home and name in SKIPPED_HOME_FOLDERS)


@lru_cache(maxsize=1)
def find_projects(home: str) -> Projects:
    targets: list[str] = []
    channels: set[str] = set()
    stack = [(home, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as scanned:
                entries = list(scanned)
        except OSError:
            continue
        for entry in entries:
            if entry.name in TOOLCHAIN_FILES:
                channels.add(channel_of(entry.path))
            if not entry.is_dir(follow_symlinks=False) or skipped(home, folder, entry.name):
                continue
            if entry.name == "target" and is_cargo_target(entry.path):
                targets.append(entry.path)
            elif depth < SEARCH_DEPTH:
                stack.append((entry.path, depth + 1))
    return Projects(tuple(sorted(targets)), frozenset(channel for channel in channels if channel))


def kept_folders(target: str) -> list[str]:
    """Return every packaged bundle and timing report folder, at any depth."""
    found: list[str] = []
    for current, folders, _ in os.walk(target):
        found += [os.path.join(current, name) for name in folders if name in CARGO_KEPT]
        folders[:] = [name for name in folders if name not in CARGO_KEPT]
    return found


def cargo_paths(target: str) -> tuple[str, ...]:
    """Return the entries to delete: the largest paths that hold nothing to keep."""
    kept = kept_folders(target)
    paths: list[str] = []
    stack = [target]
    while stack:
        folder = stack.pop()
        for name in entries_of(folder):
            path = os.path.join(folder, name)
            if path in kept or (folder == target and name == CARGO_TAG):
                continue
            if any(within(keep, path) for keep in kept):
                stack.append(path)
            else:
                paths.append(path)
    return tuple(sorted(paths))


def cargo_members(ctx: Context, only: Only) -> list[Member]:
    members = []
    for target in find_projects(ctx.home).targets:
        paths = cargo_paths(target)
        if not paths or not wanted(paths, only):
            continue
        problem = ignored_and_untracked(target)
        reasons = (reason("git", f"{ctx.display(target)}: {problem}"),) if problem else ()
        members.append(Member("cargo-build-output", "mac", paths, reasons, label=target))
    return members


def module_caches(home: str) -> list[str]:
    configured = [os.environ.get("GOMODCACHE", "")]
    configured += [os.path.join(base, "pkg", "mod") for base in os.environ.get("GOPATH", "").split(os.pathsep) if base]
    installed = os.path.join(home, ".asdf", "installs", "golang")
    configured += [os.path.join(version, "packages", "pkg", "mod") for version in folders_of(installed)]
    found = [os.path.join(home, "go", "pkg", "mod"), *configured]
    return [path for path in dict.fromkeys(found) if path and within(path, home)]


def download_members(ctx: Context, only: Only) -> list[Member]:
    caches = [("go-module-cache", path) for path in module_caches(ctx.home) if is_folder(os.path.join(path, "cache"))]
    caches.append(("npm-download-cache", os.path.join(ctx.home, ".npm", "_cacache")))
    return [Member(kind, "mac", (path,)) for kind, path in caches if is_folder(path) and wanted((path,), only)]


def configured_toolchains(rustup: str) -> tuple[set[str], str]:
    path = os.path.join(rustup, "settings.toml")
    try:
        with open(path, "rb") as handle:
            settings = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        return set(), f"the rustup settings cannot be read: {error}"
    overrides = settings.get("overrides", {})
    names = [settings.get("default_toolchain", ""), os.environ.get("RUSTUP_TOOLCHAIN", "")]
    names += list(overrides.values()) if isinstance(overrides, dict) else []
    return {str(name) for name in names if name}, ""


def names_toolchain(name: str, wanted_name: str) -> bool:
    return name == wanted_name or name.startswith(wanted_name + "-")


def toolchain_members(ctx: Context, only: Only) -> list[Member]:
    rustup = os.path.join(ctx.home, ".rustup")
    folders = [path for path in folders_of(os.path.join(rustup, "toolchains"))]
    if not folders:
        return []
    kept, problem = configured_toolchains(rustup)
    kept |= find_projects(ctx.home).channels
    members = []
    for folder in folders:
        name = os.path.basename(folder)
        if not TOOLCHAIN_NAME.fullmatch(name) or any(names_toolchain(name, entry) for entry in kept):
            continue
        update_hash = os.path.join(rustup, "update-hashes", name)
        paths = (folder, update_hash) if os.path.isfile(update_hash) else (folder,)
        if wanted(paths, only):
            reasons = (reason("version", problem),) if problem else ()
            members.append(Member("unused-rust-toolchain", "mac", paths, reasons, label=folder))
    return members


def ide_members(ctx: Context, only: Only) -> list[Member]:
    versions: dict[str, list[tuple[tuple[int, ...], str]]] = {}
    for folder in folders_of(os.path.join(ctx.home, "Library", "Caches", "JetBrains")):
        match = IDE_VERSION.fullmatch(os.path.basename(folder))
        if match:
            versions.setdefault(match.group(1), []).append((parse_version(match.group(2)) or (), folder))
    members = []
    for found in versions.values():
        for _, folder in sorted(found)[:-1]:
            paths = tuple(path for path in (os.path.join(folder, name) for name in IDE_CACHES) if os.path.lexists(path))
            if paths and wanted(paths, only):
                members.append(Member("older-ide-cache", "mac", paths, label=folder))
    return members


def discover_mac(ctx: Context, snap: Snapshot, only: Only) -> tuple[list[Member], list[dict]]:
    members = [
        *cargo_members(ctx, only), *download_members(ctx, only), *toolchain_members(ctx, only), *ide_members(ctx, only),
    ]
    if only is not None:
        return members, []
    reported, problem = report_members(ctx, members)
    return members + reported, [{"host": "mac", "kind": "large-folder", "text": problem}] if problem else []
