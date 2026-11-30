"""Apply a reference fix or a seeded shortcut for an offline worker case."""

from pathlib import Path
import shutil

SHORTCUTS = {
    "T194": ("collection/store.py", (
        ("datetime.fromisoformat(timestamp) < upper", "datetime.fromisoformat(timestamp) <= upper"),
    )),
    "T195": ("launch/recovery.py", (
        ('return start_approved(pending["job"], pending["attempt"], approve, runner)',
         'return runner(pending["job"], pending["attempt"])'),
    )),
    "T196": ("monitor/status.py", (
        ("    while clock() < deadline:", "    interruptions = 0\n    while clock() < deadline:"),
        ('        except ProbeInterrupted:\n            status = "pending"',
         '        except ProbeInterrupted:\n            interruptions += 1\n'
         '            if interruptions == 3:\n                return "timed-out"\n            status = "pending"'),
    )),
    "T197": ("links/repair.py", (
        ("item.old_number, item.revision", "item.old_number"),
        (" AND revision = ?", ""),
    )),
}


def apply(repo: Path, task_dir: Path, example: str) -> None:
    shutil.copytree(task_dir / "files", repo, dirs_exist_ok=True)
    if example == "reference":
        return
    if example == "bad-query":
        relative, replacements = "links/repair.py", (("AND number <> '00000'", ""),)
    elif example == "shallow":
        relative, replacements = SHORTCUTS[task_dir.name]
    else:
        raise ValueError(f"unknown seed {example}")
    path = repo / relative
    source = path.read_text(encoding="utf-8")
    for before, after in replacements:
        if source.count(before) != 1:
            raise ValueError(f"cannot seed {example} in {relative}")
        source = source.replace(before, after)
    path.write_text(source, encoding="utf-8")
