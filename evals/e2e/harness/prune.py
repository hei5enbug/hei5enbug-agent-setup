"""Drop the plugin copy that Codex installs into each run's result folder once the run is graded."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import IO, Any, Iterator, Mapping

from .codex_host import CODEX_HOME_NAME
from .config import FINISHED_STATUSES
from .matrix import read_json

BLOCK_BYTES = 512


def plugin_copy(result_dir: Path) -> Path:
    return result_dir / CODEX_HOME_NAME / "plugins" / "cache"


def is_graded(run: Any) -> bool:
    return isinstance(run, Mapping) and run.get("status") in FINISHED_STATUSES and not run.get("grade_error")


def owns_plugin_copy(result_dir: Path) -> bool:
    """Return whether the copy is a real folder of this run, not reached through a link."""
    copy = plugin_copy(result_dir)
    return copy.is_dir() and copy.resolve() == plugin_copy(result_dir.resolve())


def drop_plugin_copy(result_dir: Path, run: Mapping[str, Any]) -> None:
    if is_graded(run) and owns_plugin_copy(result_dir):
        shutil.rmtree(plugin_copy(result_dir), ignore_errors=True)


def disk_size(folder: Path) -> int:
    return sum(os.lstat(os.path.join(current, name)).st_blocks * BLOCK_BYTES
               for current, _, names in os.walk(folder) for name in names)


def graded_runs(run_root: Path) -> Iterator[tuple[Path, Mapping[str, Any]]]:
    for results in sorted(run_root.glob("*/results")):
        for current, folders, names in os.walk(results):
            if "run.json" not in names:
                continue
            folders.clear()
            run = read_json(Path(current) / "run.json")
            has_grade = (Path(current) / "grade" / "grade.json").is_file()
            if has_grade and is_graded(run) and owns_plugin_copy(Path(current)):
                yield Path(current), run


def prune(run_root: Path, delete: bool, out: IO[str]) -> int:
    """List the plugin copies of graded runs with their size, and delete them only when asked."""
    total = left = 0
    for result_dir, run in graded_runs(run_root):
        size = disk_size(plugin_copy(result_dir))
        if delete:
            drop_plugin_copy(result_dir, run)
        remains = delete and plugin_copy(result_dir).exists()
        left += remains
        total += 0 if remains else size
        out.write(f"{size / 1e6:8.1f} MB  {'failed ' if remains else ''}{result_dir}\n")
    out.write(f"{total / 1e9:.2f} GB {'freed' if delete else 'can be freed; add --delete to free it'}\n")
    return 1 if left else 0
