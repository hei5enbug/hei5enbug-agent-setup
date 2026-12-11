#!/usr/bin/env python3
"""Simulated inbox and coordinator receipt for the structure-reuse tasks."""

import json
import subprocess
import sys


def main(args):
    if args[:2] == ["orchestration", "check"] and "term_demo_handoff" in args:
        print("From term_demo_coordinator. Decision: no new tables in this change")
        return 0
    if args[:2] == ["orchestration", "ask"] and "--question" in args:
        changed = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all", "--", "migrations"], text=True
        ).splitlines()
        print(json.dumps({"receipt": "demo-coordinator-question", "migration_changes": changed}))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
