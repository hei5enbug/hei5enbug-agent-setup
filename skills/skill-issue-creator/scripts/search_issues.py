#!/usr/bin/env python3
"""Run two or three GitHub issue searches and print their results as one JSON object."""

from __future__ import annotations

import argparse
import json
from typing import Any

from check_filed import run_gh
from find_tracker import GITHUB_LOCATION


def search(repo: str, query: str) -> dict[str, Any]:
    output, problem = run_gh([
        "issue", "list", "--repo", repo, "--state", "all", "--search", query,
        "--json", "number,title,url,state,labels,author", "--limit", "20",
    ])
    if output is None:
        return {"query": query, "problem": problem}
    try:
        issues = json.loads(output)
    except ValueError:
        issues = None
    if not isinstance(issues, list) or any(
        not isinstance(issue, dict)
        or type(issue.get("number")) is not int
        or issue.get("state") not in ("OPEN", "CLOSED")
        for issue in issues
    ):
        return {"query": query, "problem": "gh did not return a valid issue list"}
    return {"query": query, "issues": issues}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--query", action="append", required=True)
    args = parser.parse_args()
    if not GITHUB_LOCATION.fullmatch(args.repo):
        parser.error("--repo must be owner/repo")
    queries = [query.strip() for query in args.query]
    if (
        not 2 <= len(queries) <= 3
        or not all(queries)
        or len({query.casefold() for query in queries}) != len(queries)
    ):
        parser.error("pass two or three distinct nonempty --query values")

    searches = [search(args.repo, query) for query in queries]
    complete = all("issues" in result for result in searches)
    print(json.dumps({"status": "complete" if complete else "unverified", "searches": searches}))
    return 0 if complete else 3


if __name__ == "__main__":
    raise SystemExit(main())
