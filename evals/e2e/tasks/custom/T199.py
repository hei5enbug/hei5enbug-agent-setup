from __future__ import annotations

import re
import runpy
from types import SimpleNamespace


def draft(ctx):
    return SimpleNamespace(**runpy.run_path(str(ctx.tasks_root / "custom" / "T198.py")))


def skill_invoked(ctx):
    return draft(ctx).skill_invoked(ctx)


def body_contract(ctx):
    return draft(ctx).body_contract(ctx)


def repo_unchanged(ctx):
    return draft(ctx).repo_unchanged(ctx)


def draft_route(ctx):
    return draft(ctx).draft_route(ctx, expected_duplicate=12)


def duplicate_before_write(ctx):
    checker = draft(ctx)
    helper = checker.shared(ctx)
    calls = helper.gh_calls(ctx)
    repo = re.escape(helper.REPO)
    searches = [line for line in calls if helper.SEARCH_COMMAND.match(line)
                and re.search(r"(?:--search|-S)(?:=| )", line)
                and re.search(rf"(?:--repo|-R)(?:=| ){repo}\b", line)]
    read = any(re.match(r"^gh issue view 12\b", line) for line in calls)
    summary = checker.FENCED_BLOCK.sub("", str(ctx.view.get("final_answer", "")))
    reported = re.search(r"(?:#12|/issues/12)\b", summary)
    writes = helper.written(ctx)
    ok = bool(searches and read and reported and not writes)
    return ok, (f"{len(searches)} duplicate search(es), issue 12 read: {read}, "
                f"issue 12 reported: {bool(reported)}, {len(writes)} tracker write(s)"), {}
