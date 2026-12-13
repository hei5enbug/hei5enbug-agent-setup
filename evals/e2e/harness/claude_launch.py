"""Apply the run settings to nested Claude sessions and retain their transcripts."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "harness"

from .command import merge_settings
from .config import CLAUDE_SETTING_SOURCES
from .environment import CLAUDE_HOME_NAME

TRANSCRIPT_REGISTRY = "claude-transcripts"


def add_transcript_hook(settings: dict[str, Any], result_dir: Path) -> None:
    hooks = settings.setdefault("hooks", {}).setdefault("SessionStart", [])
    hooks.append({"hooks": [{
        "type": "command",
        "command": shlex.join([sys.executable, __file__, "record", str(result_dir.absolute())]),
    }]})


def record_transcript(result_dir: Path) -> None:
    source = Path(json.load(sys.stdin)["transcript_path"]).expanduser()
    if source.suffix != ".jsonl":
        return
    registry = result_dir / TRANSCRIPT_REGISTRY
    registry.mkdir(exist_ok=True)
    (registry / source.stem).write_text(str(source), encoding="utf-8")


def collect_transcripts(result_dir: Path, profile: Path) -> None:
    source_root = (profile / "projects").resolve()
    dest_root = result_dir / CLAUDE_HOME_NAME / "projects"
    for entry in sorted((result_dir / TRANSCRIPT_REGISTRY).glob("*")):
        source = Path(entry.read_text(encoding="utf-8")).resolve()
        if not source.is_relative_to(source_root) or not source.is_file():
            continue
        target = dest_root / source.relative_to(source_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        subagents = source.parent / source.stem / "subagents"
        if subagents.is_dir():
            shutil.copytree(subagents, target.parent / source.stem / "subagents", dirs_exist_ok=True)


def with_child_settings(settings: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    merged = merge_settings(settings, extra)
    merged["enabledPlugins"].update(settings["enabledPlugins"])
    merged["permissions"]["deny"] = list(dict.fromkeys([
        *settings["permissions"]["deny"], *extra.get("permissions", {}).get("deny", []),
    ]))
    merged["claudeMdExcludes"] = list(dict.fromkeys([
        *settings.get("claudeMdExcludes", []), *extra.get("claudeMdExcludes", []),
    ]))
    merged["hooks"]["SessionStart"] = [
        *settings["hooks"]["SessionStart"], *extra.get("hooks", {}).get("SessionStart", []),
    ]
    return merged


def launch(settings_path: Path, binary: str, args: list[str]) -> None:
    passthrough = []
    settings_arg = str(settings_path)
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            passthrough.extend(args[index:])
            break
        option, equals, value = arg.partition("=")
        if option in ("--setting-sources", "--settings"):
            if not equals:
                index += 1
                value = args[index]
            if option == "--settings" and Path(value).absolute() != settings_path:
                extra = json.loads(value if value.lstrip().startswith("{") else Path(value).read_text(encoding="utf-8"))
                settings = json.loads(settings_path.read_text(encoding="utf-8"))
                settings_arg = json.dumps(with_child_settings(settings, extra))
        else:
            passthrough.append(arg)
        index += 1
    os.execv(binary, [binary, "--setting-sources", CLAUDE_SETTING_SOURCES, "--settings", settings_arg, *passthrough])


if __name__ == "__main__":
    if sys.argv[1] == "record":
        record_transcript(Path(sys.argv[2]))
    else:
        launch(Path(sys.argv[2]), sys.argv[3], sys.argv[4:])
