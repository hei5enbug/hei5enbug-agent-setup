from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from guard_paths import _protected_path
from remote_compute import open_source
from role_runner_config import EXIT_RUN, SCRATCH_PREFIX, SCRATCH_VARIABLES, RunnerError


def scratch_environment(scratch: Path) -> dict[str, str]:
    """Return the variables that point every temp folder and tool cache of a child into its scratch folder."""
    return {name: (scratch / subpath).as_posix() for name, subpath in SCRATCH_VARIABLES.items()}


def inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def reject_overlap(scratch: Path, cwd: str, add_dirs: tuple[str, ...]) -> None:
    """Refuse a scratch folder that contains, or lies inside, the working directory or an --add-dir."""
    for directory in (cwd, *add_dirs):
        resolved = Path(directory).resolve()
        if inside(scratch, resolved) or inside(resolved, scratch):
            raise RunnerError(EXIT_RUN, f"The scratch folder {scratch} overlaps {resolved}; set TMPDIR outside the work folders")


def create_scratch(name: str | None) -> Path:
    """Create the scratch folder: a new random one, or the one a session name fixes, which must not exist with content."""
    if name is None:
        return Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX)).resolve()
    scratch = Path(tempfile.gettempdir()).resolve() / f"{SCRATCH_PREFIX}{name}"
    try:
        scratch.mkdir(mode=0o700, exist_ok=True)
    except OSError as error:
        raise RunnerError(EXIT_RUN, f"Cannot create the scratch folder {scratch}: {error}") from error
    if any(scratch.iterdir()):
        raise RunnerError(EXIT_RUN, f"The scratch folder {scratch} already holds files; another run of this session may be active")
    return scratch


@contextmanager
def scratch_folder(cwd: str, add_dirs: tuple[str, ...], name: str | None = None) -> Iterator[Path]:
    """Create a scratch folder under the system temp folder, yield its resolved path, and remove it on every exit.

    A name fixes the folder's path, so a resumed session starts from the same path as the run it continues."""
    scratch = create_scratch(name)
    try:
        reject_overlap(scratch, cwd, add_dirs)
        for subpath in SCRATCH_VARIABLES.values():
            (scratch / subpath).mkdir(parents=True, exist_ok=True)
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def git_listed(source_root: Path) -> list[str]:
    """The tracked and the untracked, not ignored, files under a folder in a Git worktree."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=source_root, capture_output=True, check=False,
        )
    except OSError as error:
        raise RunnerError(EXIT_RUN, f"Cannot start Git to list the source files: {error}") from error
    if listed.returncode:
        raise RunnerError(EXIT_RUN, f"Cannot list the worktree files of {source_root}")
    return list(set(os.fsdecode(listed.stdout).split("\0")) - {""})


def listed_sources(source_root: Path, candidates: list[str] | None = None) -> tuple[list[str], list[str]]:
    """List eligible sources and skipped hard links among the original worktree names."""
    source_root = source_root.resolve()
    names = git_listed(source_root) if candidates is None else candidates
    kept, skipped = [], []
    for name in sorted(names):
        source = source_root / name
        if ".git" in Path(name).parts or source.parent.resolve() != source.parent:
            continue
        try:
            metadata = source.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        if not stat.S_ISREG(metadata.st_mode) or _protected_path(source.as_posix(), source_root.as_posix()):
            continue
        (skipped if metadata.st_nlink > 1 else kept).append(name)
    return kept, skipped


def snapshot_sources(cwd: str, scratch: Path) -> tuple[list[str], list[str]]:
    """Copy the listed source files at their current worktree contents into the scratch folder's `repo` folder."""
    source_root = Path(cwd).resolve()
    destination = scratch / "repo"
    destination.mkdir()
    names, skipped = listed_sources(source_root)
    copied = []
    for name in names:
        with open_source(source_root, Path(name)) as (source, metadata):
            if metadata.st_nlink > 1:
                skipped.append(name)
                continue
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as output:
                shutil.copyfileobj(source, output)
            shutil.copystat(source_root / name, target, follow_symlinks=False)
            copied.append(name)
    return copied, skipped
