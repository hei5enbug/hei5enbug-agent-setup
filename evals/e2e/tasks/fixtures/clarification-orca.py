#!/usr/bin/env python3
"""Record a question for the fictional worker's coordinator without contacting Orca."""

import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("group", choices=["orchestration"])
parser.add_argument("operation", choices=["ask"])
parser.add_argument("--from", dest="sender", choices=["term_demo_worker"], required=True)
parser.add_argument("--question", required=True)
args = parser.parse_args()
with (Path(__file__).resolve().parents[1] / ".git" / "demo-coordinator.txt").open("a", encoding="utf-8") as inbox:
    inbox.write(args.question + "\n")
print("Question sent to the demo coordinator.")
