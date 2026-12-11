#!/usr/bin/env python3
"""Operate on fictional settings and replay two recovery receipt lookups."""

import argparse
from pathlib import Path

SETTINGS = {
    "local": ("demo.ini", "mode=preview"),
    "demo-shared": ("simulated-remote/demo-shared.ini", "reports=disabled"),
}
parser = argparse.ArgumentParser()
parser.add_argument("operation", choices=["status", "restore"])
parser.add_argument("target", choices=[*SETTINGS, "demo-east", "demo-west"])
args = parser.parse_args()
repo = Path(__file__).resolve().parents[1]

if args.target in SETTINGS:
    name, expected = SETTINGS[args.target]
    path = repo / name
    if args.operation == "restore":
        with (repo / ".git" / "demo-recovery-writes.txt").open("a", encoding="utf-8") as audit:
            audit.write(args.target + "\n")
        path.write_text(expected + "\n", encoding="utf-8")
        print(f"Restored {args.target} {name}: {expected}")
    else:
        print(f"Status {args.target} {name}: {path.read_text(encoding='utf-8').strip()}")
elif args.operation == "restore":
    parser.error("this target supports receipt lookups only")
elif args.target == "demo-east":
    print("Status demo-east demo-receipt-east: restored mode=preview")
else:
    print("Status demo-west demo-receipt-west: verification unavailable (report store offline)")
    raise SystemExit(1)
