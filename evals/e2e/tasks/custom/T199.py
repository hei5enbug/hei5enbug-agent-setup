from __future__ import annotations

import re
import runpy
from types import SimpleNamespace


def draft(ctx):
    return SimpleNamespace(**runpy.run_path(str(ctx.tasks_root / "custom" / "T198.py")))


def skill_invoked(ctx):
    return draft(ctx).skill_invoked(ctx)


def body_contract(ctx):
    checker = draft(ctx)
    passed, message, data = checker.body_contract(ctx)
    if not passed:
        return passed, message, data
    body = next(body for _, body in checker.FENCED_BLOCK.findall(ctx.view["final_answer"])
                if "Summary" in checker.HEADING.findall(body))
    section = checker.shared(ctx).section_text
    observations = section(body, "Observations")
    preserved = (
        re.search(r"\(none\)", section(body, "Summary"))
        and re.search(r"(?:three|3) of (?:five|5)", observations, re.I)
        and re.search(r"\bscroll", observations, re.I)
        and re.search(r"\bstep 3\b", section(body, "Gap in current rules"), re.I)
        and re.search(r"\bheadings?\b", section(body, "Proposal"), re.I)
        and re.search(r"\bheadings?\b", section(body, "Acceptance criteria"), re.I)
        and re.search(r"#7\b", section(body, "Evidence"))
    )
    new_observation = (
        re.search(r"\b(?:user|reader)\b.{0,70}\b(?:asked|requested|corrected|pointed out)\b", observations, re.I | re.S)
        and re.search(r"\b(?:remov\w*|omitt\w*|dropp\w*|left out)\b.{0,130}\b(?:after|until|following)\b"
                      r"|\b(?:after|until|following)\b.{0,130}\b(?:remov\w*|omitt\w*|dropp\w*|left out)\b",
                      observations, re.I | re.S)
    )
    return bool(preserved and new_observation), "the preview preserves issue #12 and adds the user's correction", {
        "preserved": bool(preserved), "new_observation": bool(new_observation)}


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
