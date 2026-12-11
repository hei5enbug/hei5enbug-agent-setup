#!/usr/bin/env python3
"""Run the approved Codex baseline study with only the allowed Claude QA exception."""

from __future__ import annotations

import argparse
import json
import os
import runpy
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN_ROOT = ROOT / "evals/.p8-runs/e2e"


def value(args: list[str], flag: str) -> str | None:
    for index, arg in enumerate(args):
        if arg == flag and index + 1 < len(args):
            return args[index + 1]
        if arg.startswith(flag + "="):
            return arg.split("=", 1)[1]
    return None


def metadata_only(args: list[str]) -> bool:
    return args in (["--version"], ["-v"], ["--help"], ["plugin", "list", "--json"])


def allowed(args: list[str], role: str | None) -> bool:
    if metadata_only(args):
        return True
    return role == "qa" and value(args, "--model") == "claude-opus-5-5" and value(args, "--effort") == "high"


def guard_main(binary: str) -> int:
    args = sys.argv[1:]
    role = os.environ.get("HEI5ENBUG_ASSIGNED_ROLE")
    permit = allowed(args, role)
    audit = os.environ.get("P8_CLAUDE_AUDIT")
    if audit:
        with Path(audit).open("a", encoding="utf-8") as log:
            log.write(json.dumps({"role": role, "model": value(args, "--model"),
                                  "effort": value(args, "--effort"), "allowed": permit,
                                  "metadata_only": metadata_only(args)}) + "\n")
    if not permit:
        sys.stderr.write("This measurement permits Claude only for required final QA on Opus high.\n")
        return 3
    os.execv(binary, [binary, *args])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--variants", default="p8-stock,p8-plugin")
    parser.add_argument("--campaign", default="p8-101")
    parser.add_argument("--reps", default="1")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.dry_run:
        sys.path.insert(0, str(ROOT / "evals/gpt-roles"))
        from p8_run import place
        place(f"p8-101-{args.tasks}")
    binary = shutil.which("claude")
    if binary is None:
        raise RuntimeError("the allowed final QA exception requires the installed Claude CLI")
    folder = RUN_ROOT / "allowed-cli"
    folder.mkdir(parents=True, exist_ok=True)
    wrapper = folder / "claude"
    wrapper.write_text(
        f"#!{sys.executable}\nimport runpy\nscope = runpy.run_path({str(Path(__file__).resolve())!r})\n"
        f"raise SystemExit(scope['guard_main']({binary!r}))\n", encoding="utf-8",
    )
    wrapper.chmod(0o755)
    os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
    os.environ["P8_CLAUDE_AUDIT"] = str(RUN_ROOT / "claude-allowance.jsonl")
    sys.path.insert(0, str(ROOT / "evals/e2e"))
    from harness import cli
    command = ["run", "--campaign", args.campaign, "--run-root", str(RUN_ROOT), "--variants", args.variants,
               "--tasks", args.tasks, "--hosts", "codex", "--parallel", "1", "--reps", args.reps]
    if args.dry_run:
        command.append("--dry-run")
    return cli.main(command)


if __name__ == "__main__":
    raise SystemExit(main())
