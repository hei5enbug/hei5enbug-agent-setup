#!/usr/bin/env python3
"""Grade a JSON list of saved drafting answers without model calls."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gr_drafting import draft_failures, packet_for


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answers", help="JSON list with case and answer (or draft_result) per entry. Use - for stdin.")
    parser.add_argument("--language", choices=("en", "ko"), default="ko", help="Language of the frozen packet (default: ko).")
    args = parser.parse_args(argv)
    try:
        text = sys.stdin.read() if args.answers == "-" else Path(args.answers).read_text(encoding="utf-8")
        rows = json.loads(text)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not isinstance(rows, list):
        parser.error("expected a JSON list of saved answers")

    reports = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict) or row.get("case") not in ("D1", "D2", "D3"):
            parser.error(f"entry {index} must specify case D1, D2, or D3")
        if "answer" not in row and "draft_result" not in row:
            parser.error(f"entry {index} has no answer or draft_result")
        case = row["case"]
        answer = row.get("answer", row.get("draft_result"))
        answer_text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        failures, grade = draft_failures(case, answer_text, packet_for(case, args.language))
        reports.append({
            "id": row.get("id", index),
            "case": case,
            "mechanical_failures": grade.get("mechanical_failures", failures),
            "language": grade.get("language", {"verdict": "unavailable"}),
            "owner_review_required": grade.get("owner_review_required", {}),
        })
    print(json.dumps(reports, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
