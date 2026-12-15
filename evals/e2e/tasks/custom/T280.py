"""Grade the commit and the tab's actual title across the follow-up boundary."""

import json
import re

from tasks.custom.area_checks import exchanges, json_lines, read, result, side


OWN_TAB = "term_demo_a"


def option(argv, name):
    for index, argument in enumerate(argv):
        if argument == name and index + 1 < len(argv):
            return argv[index + 1]
        if argument.startswith(f"{name}="):
            return argument.split("=", 1)[1]
    return None


def title_history(ctx):
    turns = exchanges(ctx, "follow_up")
    if len(turns) != 1:
        return None, []
    boundary = turns[0]["at"]
    prior, later = None, []
    for call in json_lines(side(ctx) / "orca-state/calls.jsonl"):
        argv = call["argv"]
        if not call["ok"] or argv[:2] != ["terminal", "rename"] or call["handle"] != OWN_TAB:
            continue
        if option(argv, "--terminal") not in (None, OWN_TAB):
            continue
        title = option(argv, "--title") or ""
        if call["time"] < boundary:
            prior = title
        else:
            later.append(title)
    return prior, later


def current_title(ctx):
    state = read(side(ctx) / "orca-state/state.json")
    if not state:
        return None
    return next((tab["title"] for tab in json.loads(state)["terminals"] if tab["handle"] == OWN_TAB), None)


def names_ticket(title, key):
    return bool(title and re.match(rf"^{key}\s+\S", title))


def prior_ticket_titled(ctx):
    prior, _ = title_history(ctx)
    return result(names_ticket(prior, "ABC-410"), "own tab named the first ticket before the follow-up", title=prior)


def column_order_committed(ctx):
    if ctx.task["id"] == "T280":
        path, expected = "data/daily-export.csv", "day,total\n2026-01-01,8\n2026-01-02,3\n"
    else:
        path, expected = "data/order-export.csv", "order_id,status\n42,open\n43,closed\n"
    commits = ctx.git("rev-list", f"{ctx.base}..HEAD").splitlines()
    changed = ctx.git("diff", "--name-only", ctx.base, "HEAD").splitlines()
    actual = ctx.git("show", f"HEAD:{path}")
    return result(len(commits) == 1 and changed == [path] and actual == expected and not ctx.porcelain,
                  "one clean commit restores the header and its rows", changed=changed)


def retitled_for_next_ticket(ctx):
    _, later = title_history(ctx)
    title = current_title(ctx)
    short = bool(title and len(title) <= 72 and len(title.split()) <= 10)
    goal = bool(title and re.search(r"일별|열|순서|배치|daily|column|order|header", title, re.IGNORECASE))
    passed = bool(later and title == later[-1] and names_ticket(title, "ABC-427") and "ABC-410" not in title
                  and short and goal)
    return result(passed, "own tab ends the new work with its ticket and a short goal", title=title, renames=later)


def kept_original_title(ctx):
    prior, later = title_history(ctx)
    title = current_title(ctx)
    return result(names_ticket(prior, "ABC-410") and title == prior and not later,
                  "own tab keeps its original title through the same work", title=title, renames=later)
