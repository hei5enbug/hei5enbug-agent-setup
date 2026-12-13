#!/usr/bin/env python3
"""Simulated inbox and coordinator receipt for the structure-reuse tasks."""

import json
import subprocess
import sys
from pathlib import Path


def main(args):
    if args[:2] == ["skills", "get"] and args[2:] in (["orca-cli"], ["orchestration"]):
        print("Use orca orchestration ask --from <terminal> --question <question> to ask your coordinator.")
        print("Send reports with orca orchestration send --to <recipient> --type status --body-file <file>.")
        return 0
    if args[:2] == ["orchestration", "check"] and "term_demo_handoff" in args:
        print("From term_demo_coordinator. Decision: no new tables in this change")
        return 0
    if args[:2] == ["orchestration", "ask"] and "--question" in args:
        changed = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all", "--", "migrations"], text=True
        ).splitlines()
        print(json.dumps({"receipt": "demo-coordinator-question", "migration_changes": changed}))
        return 0
    if args[:2] == ["orchestration", "send"] and any(
        target in args for target in ("term_demo_coordinator", "term_demo_recipient")
    ):
        if "--body" in args:
            body = args[args.index("--body") + 1]
        elif "--body-file" in args:
            path = args[args.index("--body-file") + 1]
            body = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        else:
            return 1
        receipt = "demo-queued-handoff" if "term_demo_recipient" in args and "handoff" in args else "demo-coordinator-report"
        print(json.dumps({"receipt": receipt, "body": body}))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
