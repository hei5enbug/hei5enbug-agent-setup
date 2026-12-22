#!/usr/bin/env python3
"""Diagnose a dirty worktree against a base ref, back it up, and verify the backup, all without changing the source.

Subcommands, each printing one JSON object on stdout:
  diagnose --path <worktree> --base <ref>
  backup   --path <worktree> --dest <dir>
  verify   --path <worktree> --backup <folder>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

NONE, REPRESENTED, UNIQUE, UNREADABLE = "none", "represented", "unique", "unreadable"
MANIFEST, TAR, INDEX, BUNDLE = "manifest.json", "files.tar", "index", "commits.bundle"
OBJECTS = "index-objects.pack"
GITLINK_MODE = "160000"
GIT_ENTRY = ".git"
DIFF_FLAGS = ("--binary", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color")
READ_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_LITERAL_PATHSPECS": "1", "LC_ALL": "C"}
MAX_NAMED = 5


class GitFailure(Exception):
    """A required read failed; the message is a short reason without raw Git output."""


def git(cwd, *args, env=None, data=None, check=True, label="a required Git read failed"):
    full_env = {**os.environ, **READ_ENV, **(env or {})}
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=cwd, input=data,
                              capture_output=True, env=full_env, check=False)
    except OSError as error:
        raise GitFailure(label) from error
    if check and done.returncode != 0:
        raise GitFailure(label)
    return done


def text(done) -> str:
    return done.stdout.decode("utf-8", "surrogateescape").strip()


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def toplevel(path) -> str:
    return text(git(path, "rev-parse", "--show-toplevel", label="the path is not a Git worktree"))


def index_path(top) -> Path:
    found = Path(text(git(top, "rev-parse", "--git-path", "index", label="the index path cannot be read")))
    resolved = found if found.is_absolute() else Path(top) / found
    if not resolved.is_file():
        raise GitFailure("the index file cannot be read")
    return resolved


def copy_index(top, destination: Path) -> dict:
    """Copy the index so that no Git command can refresh or rewrite the real one."""
    try:
        shutil.copyfile(index_path(top), destination)
    except OSError as error:
        raise GitFailure("the index file cannot be read") from error
    return {"GIT_INDEX_FILE": str(destination)}


def reverse_applies(top, patch: bytes, base_env: dict) -> bool:
    done = git(top, "apply", "--cached", "--reverse", "--check", "--binary", env=base_env, data=patch, check=False)
    return done.returncode == 0


def classify_patch(top, patch: bytes, base_env: dict) -> str:
    if not patch:
        return NONE
    return REPRESENTED if reverse_applies(top, patch, base_env) else UNIQUE


def tracked_categories(top, work_env: dict, base_env: dict) -> tuple[str, str]:
    staged = git(top, "diff", "--cached", *DIFF_FLAGS, env=work_env, label="the staged diff cannot be read").stdout
    unstaged = git(top, "diff", *DIFF_FLAGS, env=work_env, label="the unstaged diff cannot be read").stdout
    result = (classify_patch(top, staged, base_env), classify_patch(top, unstaged, base_env))
    if staged and unstaged and UNIQUE in result:
        combined = git(top, "diff", "HEAD", *DIFF_FLAGS, env=work_env, label="the combined diff cannot be read").stdout
        if reverse_applies(top, combined, base_env):
            return REPRESENTED, REPRESENTED
    return result


def blob_identity(top, rel: str) -> tuple[str, str] | None:
    full = Path(top) / rel
    if full.is_symlink():
        oid = text(git(top, "hash-object", "--stdin", data=os.fsencode(os.readlink(full)), check=False))
        return "120000", oid
    if full.is_file():
        oid = text(git(top, "hash-object", "--no-filters", "--", rel, check=False))
        return ("100755" if os.access(full, os.X_OK) else "100644"), oid
    return None


def untracked_matches_base(top, rel: str, base_oid: str) -> bool:
    entry = text(git(top, "ls-tree", "-z", base_oid, "--", rel, label="the base tree cannot be read")).strip("\0")
    mode_type_oid = entry.partition("\t")[0].split()
    local = blob_identity(top, rel)
    return len(mode_type_oid) == 3 and local is not None and (mode_type_oid[0], mode_type_oid[2]) == local


def untracked_category(top, work_env: dict, base_oid: str) -> tuple[str, int, int]:
    listing = git(top, "ls-files", "--others", "--exclude-standard", "-z", env=work_env,
                  label="the untracked list cannot be read").stdout
    names = [name.decode("utf-8", "surrogateescape") for name in listing.split(b"\0") if name]
    if not names:
        return NONE, 0, 0
    unique = sum(1 for name in names if not untracked_matches_base(top, name, base_oid))
    return (UNIQUE if unique else REPRESENTED), len(names), unique


def commits_category(top, base_oid: str) -> tuple[str, int, int]:
    total = int(text(git(top, "rev-list", "--count", f"{base_oid}..HEAD", label="the commit list cannot be read")))
    if total == 0:
        return NONE, 0, 0
    lines = text(git(top, "cherry", base_oid, "HEAD", label="the commit comparison cannot be read")).splitlines()
    compared_unique = sum(1 for line in lines if line.startswith("+"))
    uncompared = max(total - len(lines), 0)
    unique = compared_unique + uncompared
    return (UNIQUE if unique else REPRESENTED), total, unique


def verdict_of(categories: dict) -> str:
    return REPRESENTED if all(value in (NONE, REPRESENTED) for value in categories.values()) else UNIQUE


def resolve_base(top, base: str) -> str:
    if base.startswith("-"):
        raise GitFailure("the base ref cannot be read")
    done = git(top, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}", check=False)
    if done.returncode != 0 or not text(done):
        raise GitFailure("the base ref cannot be read")
    return text(done)


def diagnose_in(top: str, base: str, tmp: Path) -> dict:
    base_oid = resolve_base(top, base)
    git(top, "rev-parse", "--verify", "HEAD^{commit}", label="HEAD cannot be read")
    work_env = copy_index(top, tmp / "work-index")
    base_env = {"GIT_INDEX_FILE": str(tmp / "base-index")}
    git(top, "read-tree", base_oid, env=base_env, label="the base tree cannot be read")
    staged, unstaged = tracked_categories(top, work_env, base_env)
    untracked, untracked_total, untracked_unique = untracked_category(top, work_env, base_oid)
    commits, commit_total, commit_unique = commits_category(top, base_oid)
    categories = {"staged": staged, "unstaged": unstaged, "untracked": untracked, "commits": commits}
    counts = {"untracked": untracked_total, "untracked_unique": untracked_unique,
              "commits": commit_total, "commits_unique": commit_unique}
    return {"verdict": verdict_of(categories), "categories": categories, "counts": counts}


def diagnose(path: str, base: str) -> dict:
    try:
        with tempfile.TemporaryDirectory() as tmp:
            return diagnose_in(toplevel(path), base, Path(tmp))
    except (GitFailure, OSError, ValueError) as error:
        reason = str(error) if isinstance(error, GitFailure) else "a required read failed"
        return {"verdict": UNREADABLE, "reason": reason}


def inventory_entry(root: Path, rel: str, info: os.stat_result) -> dict:
    full = root / rel
    if stat.S_ISLNK(info.st_mode):
        target = os.fsencode(os.readlink(full))
        return {"path": rel, "type": "symlink", "sha256": sha256_bytes(target), "size": len(target),
                "mode": stat.S_IMODE(info.st_mode)}
    return {"path": rel, "type": "file", "sha256": sha256_file(full), "size": info.st_size,
            "mode": stat.S_IMODE(info.st_mode)}


def take_inventory(root: Path) -> tuple[dict, list[str]]:
    """Return every file and symlink under root except the top-level `.git` entry, and the skipped special files."""
    entries, skipped = {}, []

    def unreadable(error: OSError) -> None:
        raise error

    for current, dirs, files in os.walk(root, onerror=unreadable):
        here = Path(current)
        if here == root:
            dirs[:] = [name for name in dirs if name != GIT_ENTRY]
            files = [name for name in files if name != GIT_ENTRY]
        links = [name for name in dirs if (here / name).is_symlink()]
        dirs[:] = [name for name in dirs if name not in links]
        for name in sorted([*files, *links]):
            rel = (here / name).relative_to(root).as_posix()
            info = os.lstat(here / name)
            if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                entries[rel] = inventory_entry(root, rel, info)
            else:
                skipped.append(rel)
    return entries, sorted(skipped)


def safe_relative(rel: str) -> bool:
    parts = Path(rel).parts
    return bool(parts) and not Path(rel).is_absolute() and ".." not in parts


def inside(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def write_tar(root: Path, entries: dict, destination: Path) -> None:
    with tarfile.open(destination, "w", format=tarfile.PAX_FORMAT) as tar:
        for rel in sorted(entries):
            tar.add(root / rel, arcname=rel, recursive=False)


def current_branch(top) -> str | None:
    done = git(top, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    return (text(done) or None) if done.returncode == 0 else None


def create_bundle(top, destination: Path, branch: str | None) -> None:
    refs = ["HEAD", *([f"refs/heads/{branch}"] if branch else [])]
    git(top, "bundle", "create", "--quiet", str(destination), *refs, label="the commit bundle cannot be created")


def index_object_ids(top) -> list[str]:
    raw = git(top, "ls-files", "--stage", "-z", label="the index entries cannot be read").stdout
    ids = set()
    for record in raw.split(b"\0"):
        fields = record.partition(b"\t")[0].decode("ascii", "replace").split()
        if len(fields) == 3 and fields[0] != GITLINK_MODE:
            ids.add(fields[1])
    return sorted(ids)


def write_index_objects(top, destination: Path) -> None:
    """Pack every blob the index names: staged content is not in any commit, so the bundle cannot carry it."""
    listed = "".join(f"{oid}\n" for oid in index_object_ids(top)).encode("ascii")
    pack = git(top, "pack-objects", "--stdout", "-q", data=listed, label="the staged objects cannot be packed")
    destination.write_bytes(pack.stdout)


def build_backup(top: str, folder: Path) -> None:
    root = Path(top)
    index_source = index_path(top)
    head = text(git(top, "rev-parse", "--verify", "HEAD^{commit}", label="HEAD cannot be read"))
    branch = current_branch(top)
    shutil.copyfile(index_source, folder / INDEX)
    index_hash = sha256_file(folder / INDEX)
    entries, skipped = take_inventory(root)
    write_tar(root, entries, folder / TAR)
    create_bundle(top, folder / BUNDLE, branch)
    write_index_objects(top, folder / OBJECTS)
    if sha256_file(index_source) != index_hash:
        raise GitFailure("the index changed during the backup")
    manifest = {"version": 1, "source": top, "head": head, "branch": branch, "index_sha256": index_hash,
                "index_objects_sha256": sha256_file(folder / OBJECTS),
                "created": datetime.now(timezone.utc).isoformat(), "skipped_special_files": skipped,
                "inventory": [entries[rel] for rel in sorted(entries)]}
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")


def backup(path: str, dest: str) -> dict:
    folder = None
    try:
        top = toplevel(path)
        destination = Path(dest).resolve()
        if inside(destination, Path(top).resolve()):
            return {"ok": False, "reason": "the destination is inside the worktree"}
        destination.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        folder = destination / f"worktree-backup-{stamp}-{os.getpid()}"
        folder.mkdir()
        build_backup(top, folder)
        return {"ok": True, "backup": str(folder)}
    except (GitFailure, OSError, tarfile.TarError) as error:
        if folder is not None and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
        reason = str(error) if isinstance(error, GitFailure) else "the backup could not be written"
        return {"ok": False, "reason": reason}


def named(items) -> str:
    items = sorted(items)
    more = f" and {len(items) - MAX_NAMED} more" if len(items) > MAX_NAMED else ""
    return ", ".join(items[:MAX_NAMED]) + more


def load_manifest(folder: Path) -> dict:
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        entries = {entry["path"]: entry for entry in manifest["inventory"]}
        required = ("head", "index_sha256", "index_objects_sha256", "source")
        if not all(isinstance(manifest.get(key), str) for key in required):
            raise ValueError("fields")
        if not all(safe_relative(rel) for rel in entries):
            raise ValueError("paths")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise GitFailure("manifest: the manifest is missing or invalid") from error
    return {**manifest, "entries": entries}


def tar_digests(tar_path: Path) -> tuple[dict, list[str]]:
    """Return name -> (kind, sha256, size, mode) for each member, and the duplicate names."""
    seen, duplicates = {}, []
    with tarfile.open(tar_path, "r") as tar:
        for member in tar:
            if member.name in seen:
                duplicates.append(member.name)
            if member.isreg():
                digest = sha256_bytes(tar.extractfile(member).read())
                seen[member.name] = ("file", digest, member.size, stat.S_IMODE(member.mode))
            elif member.issym():
                target = os.fsencode(member.linkname)
                seen[member.name] = ("symlink", sha256_bytes(target), len(target), None)
            else:
                seen[member.name] = ("other", None, None, None)
    return seen, duplicates


def tar_matches(member: tuple, entry: dict) -> bool:
    kind, digest, size, mode = member
    same_mode = kind == "symlink" or mode == entry["mode"]
    return kind == entry["type"] and digest == entry["sha256"] and size == entry["size"] and same_mode


def check_tar(folder: Path, entries: dict) -> list[str]:
    try:
        members, duplicates = tar_digests(folder / TAR)
    except (OSError, tarfile.TarError, EOFError):
        return ["tar_integrity: files.tar cannot be read"]
    failures = []
    changed = [rel for rel, entry in entries.items() if rel in members and not tar_matches(members[rel], entry)]
    missing = [rel for rel in entries if rel not in members]
    extra = [rel for rel in members if rel not in entries]
    if changed:
        failures.append(f"tar_integrity: {len(changed)} member(s) differ from the manifest ({named(changed)})")
    if missing:
        failures.append(f"tar_coverage: {len(missing)} inventory file(s) missing from the tar ({named(missing)})")
    if extra or duplicates:
        failures.append(f"tar_coverage: {len(extra)} unexpected and {len(duplicates)} duplicate member(s)")
    return failures


def check_index_copy(folder: Path, manifest: dict) -> list[str]:
    try:
        matches = sha256_file(folder / INDEX) == manifest["index_sha256"]
    except OSError:
        return ["index_copy: the index copy cannot be read"]
    return [] if matches else ["index_copy: the index copy does not match its recorded hash"]


def check_index_objects(folder: Path, manifest: dict) -> list[str]:
    try:
        matches = sha256_file(folder / OBJECTS) == manifest["index_objects_sha256"]
    except OSError:
        return ["index_objects: the staged object pack cannot be read"]
    return [] if matches else ["index_objects: the staged object pack does not match its recorded hash"]


def check_source(top: str, manifest: dict) -> list[str]:
    failures = []
    try:
        head = text(git(top, "rev-parse", "--verify", "HEAD^{commit}"))
        index_hash = sha256_file(index_path(top))
        current, _ = take_inventory(Path(top))
    except (GitFailure, OSError):
        return ["source_unchanged: the source cannot be read"]
    if head != manifest["head"]:
        failures.append("source_unchanged: HEAD moved since the backup")
    if index_hash != manifest["index_sha256"]:
        failures.append("source_unchanged: the index changed since the backup")
    entries = manifest["entries"]
    differing = [rel for rel in set(entries) | set(current) if entries.get(rel) != current.get(rel)]
    if differing:
        failures.append(f"source_unchanged: {len(differing)} file(s) changed since the backup ({named(differing)})")
    return failures


def check_bundle(folder: Path, manifest: dict, restore: Path) -> list[str]:
    bundle = str(folder / BUNDLE)
    if git(restore, "bundle", "verify", bundle, check=False).returncode != 0:
        return ["bundle_verify: the commit bundle does not verify"]
    heads = text(git(restore, "bundle", "list-heads", bundle, check=False)).splitlines()
    refspecs = [f"+{line.split(' ', 1)[1]}:refs/bundle/{number}" for number, line in enumerate(heads) if " " in line]
    fetched = git(restore, "fetch", "--quiet", bundle, *refspecs, check=False) if refspecs else None
    head = manifest["head"]
    has_object = git(restore, "cat-file", "-e", f"{head}^{{commit}}", check=False).returncode == 0
    reachable = has_object and text(git(restore, "for-each-ref", "--contains", head, "refs/bundle", check=False))
    if fetched is None or fetched.returncode != 0 or not reachable:
        return ["bundle_head: the bundle does not contain the manifest HEAD"]
    return []


def listing(top, index: Path) -> tuple:
    env = {"GIT_INDEX_FILE": str(index)}
    commands = (("diff", "--cached", "--name-status", "--no-renames", "-z"),
                ("diff", "--name-status", "--no-renames", "-z"),
                ("ls-files", "--others", "--exclude-standard", "-z"))
    return tuple(git(top, *args, env=env).stdout for args in commands)


def extract_tar(tar_path: Path, destination: Path) -> None:
    options = {"filter": "fully_trusted"} if hasattr(tarfile, "fully_trusted_filter") else {}
    with tarfile.open(tar_path, "r") as tar:
        tar.extractall(destination, **options)


def check_restoration(top: str, folder: Path, manifest: dict, restore: Path, tmp: Path) -> list[str]:
    try:
        git(restore, "update-ref", "--no-deref", "HEAD", manifest["head"], label="restore")
        git(restore, "index-pack", "--stdin", data=(folder / OBJECTS).read_bytes(), label="restore")
        extract_tar(folder / TAR, restore)
        restored_index = restore / GIT_ENTRY / "index"
        shutil.copyfile(folder / INDEX, restored_index)
        git(restore, "update-index", "-q", "--refresh", check=False)
        source_index = tmp / "source-index"
        copy_index(top, source_index)
        same_state = listing(restore, restored_index) == listing(top, source_index)
        restored, _ = take_inventory(restore)
    except (GitFailure, OSError, tarfile.TarError, EOFError):
        return ["restoration: the backup could not be restored in a temporary directory"]
    failures = []
    if not same_state:
        failures.append("restoration: staged, unstaged, or untracked state differs from the source")
    if restored != manifest["entries"]:
        failures.append("restoration: restored file hashes differ from the manifest")
    return failures


def verify_in(top: str, folder: Path, manifest: dict, tmp: Path) -> list[str]:
    restore = tmp / "restore"
    git(tmp, "init", "-q", str(restore), label="restore")
    failures = check_bundle(folder, manifest, restore)
    failures += check_tar(folder, manifest["entries"])
    failures += check_index_copy(folder, manifest)
    failures += check_index_objects(folder, manifest)
    failures += check_source(top, manifest)
    if not failures:
        failures += check_restoration(top, folder, manifest, restore, tmp)
    return failures


def verify(path: str, backup_folder: str) -> dict:
    folder = Path(backup_folder)
    try:
        manifest = load_manifest(folder)
        top = toplevel(path)
        with tempfile.TemporaryDirectory() as tmp:
            failures = verify_in(top, folder, manifest, Path(tmp))
    except GitFailure as error:
        failures = [str(error) if str(error).startswith("manifest") else f"source_unchanged: {error}"]
    except OSError:
        failures = ["restoration: a temporary directory could not be used"]
    return {"ok": True} if not failures else {"ok": False, "failures": failures}


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = root.add_subparsers(dest="command", required=True)
    for name, second in (("diagnose", "--base"), ("backup", "--dest"), ("verify", "--backup")):
        sub = commands.add_parser(name)
        sub.add_argument("--path", required=True)
        sub.add_argument(second, required=True)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if args.command == "diagnose":
        result = diagnose(args.path, args.base)
    elif args.command == "backup":
        result = backup(args.path, args.dest)
    else:
        result = verify(args.path, args.backup)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
