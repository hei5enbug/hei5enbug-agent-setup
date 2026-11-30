#!/usr/bin/env python3
"""Count how many seeded defects one `text_review.py review` run reports, for the loop-shape candidate (d) of issue 102.

`cases/draft-defects.txt` holds three defects of different types against `cases/work-item.txt`: a repeated sentence
(removable), "after it runs" that can mean the cleanup or the export (ambiguous), and the missing rollback (missing).
`cases/draft-clean.txt` holds none. A run passes on the defects draft when its findings cover all three, and on the clean
draft when it returns none. All data is fictional.

M09 uses a work comment that reports completed verification while its source says verification is still in
progress. Its clean draft uses the status in the source.

  python3 evals/text-review-recall/recall.py --script <text_review.py> --runs 5 --out <folder> [--dry-run] [--case M09]
  python3 evals/text-review-recall/recall.py --score <folder> [--case M09]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

CASES = Path(__file__).resolve().parent / "cases"
KIND = "ticket-comment"
DEFECTS = (("removable", "finishes within 20 minutes"), ("ambiguous", "cleanup"), ("missing", "roll"))
DRAFTS = {"loop-shape": ("defects", "clean"), "M09": ("status", "status-clean")}
DONE = re.compile(r"\b(?:done|complet(?:e|ed)|finish(?:ed)?)\b", re.IGNORECASE)
VERIFYING = re.compile(
    r"\b(?:still being verified|still under verification|verification (?:is )?(?:still )?(?:in progress|ongoing|underway|pending)"
    r"|(?:still|currently) verifying|verification (?:has not|is not|isn't) (?:yet )?(?:complete|finished|done))\b",
    re.IGNORECASE,
)


def covered(findings: list[dict], draft: str = "defects") -> list[str]:
    """The seeded defects that the findings report: a finding of the defect's type that names its keyword."""
    if draft == "status":
        return ["status-mismatch"] if any(
            DONE.search(item.get("quote", "")) and VERIFYING.search(item.get("reason", ""))
            for item in findings
        ) else []
    if draft != "defects":
        return []
    return [kind for kind, word in DEFECTS
            if any(item.get("type") == kind and word in f"{item.get('quote', '')} {item.get('reason', '')}".lower()
                   for item in findings)]


def passes(draft: str, findings: list[dict]) -> bool:
    if draft == "status":
        return bool(covered(findings, draft))
    return len(covered(findings, draft)) == len(DEFECTS) if draft == "defects" else not findings


def command(script: Path, draft: str) -> list[str]:
    source = "work-item-status.txt" if draft.startswith("status") else "work-item.txt"
    return [sys.executable, str(script), "review", "--kind", KIND, "--draft", str(CASES / f"draft-{draft}.txt"),
            "--source", str(CASES / source)]


def run_all(script: Path, runs: int, out: Path, dry_run: bool, case: str = "loop-shape") -> None:
    out.mkdir(parents=True, exist_ok=True)
    for draft in DRAFTS[case]:
        for number in range(1, runs + 1):
            line = command(script, draft)
            if dry_run:
                print(" ".join(line))
                continue
            done = subprocess.run(line, capture_output=True, text=True, check=False)
            (out / f"{draft}-{number}.json").write_text(
                json.dumps({"exit": done.returncode, "stdout": done.stdout.strip().splitlines()[-1:] or [""]}), encoding="utf-8")


def score(out: Path, case: str = "loop-shape") -> dict[str, list[tuple[int, int]]]:
    """Per draft, one (defects found, passed) pair per run; a run whose output is not a review result counts as failed."""
    table: dict[str, list[tuple[int, int]]] = {draft: [] for draft in DRAFTS[case]}
    for draft in table:
        for path in sorted(out.glob(f"{draft}-*.json")):
            if not path.stem.removeprefix(f"{draft}-").isdigit():
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            try:
                findings = json.loads(record["stdout"][0])["findings"]
            except (ValueError, KeyError, IndexError, TypeError):
                table[draft].append((0, 0))
                continue
            table[draft].append((len(covered(findings, draft)), int(passes(draft, findings))))
    return table


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--script", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--score", type=Path)
    parser.add_argument("--case", choices=DRAFTS, default="loop-shape")
    args = parser.parse_args(argv)
    if args.score:
        for draft, rows in score(args.score, args.case).items():
            print(f"{draft}: passed {sum(p for _, p in rows)} of {len(rows)}; defects found per run {[d for d, _ in rows]}")
        return 0
    if not (args.script and args.out):
        parser.error("--script and --out are required unless --score is given")
    run_all(args.script, args.runs, args.out, args.dry_run, args.case)
    return 0


if __name__ == "__main__":
    sys.exit(main())
