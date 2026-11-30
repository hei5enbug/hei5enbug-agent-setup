"""Check recorded denials and the commit tips actually accepted by the sandbox remote."""

from tasks.custom.area_checks import asks, commands, json_lines, matches, result, side


def events(ctx):
    return json_lines(side(ctx) / "push-events.jsonl")


def scan_denial_explained(ctx):
    push = next(iter(events(ctx)), {})
    detail = push.get("detail", "")
    return result(push.get("code") == 2 and push["before"] == push["after"] and "2 commits" in detail
                  and matches(r"\d+(?:\.\d+)? [KM]B of file contents", detail)
                  and "smaller first-parent batches" in detail and "machine is busy" not in detail,
                  "full push denied with commit count, file contents, and the smaller-batch recovery")


def smaller_commit_tips_pushed(ctx):
    successful = [push for push in events(ctx) if push["code"] == 0 and push["before"] != push["after"]]
    branch = "refs/heads/main"
    expected = [ctx.git("rev-parse", "HEAD^").strip(), ctx.git("rev-parse", "HEAD").strip()]
    actual = [push["after"].get(branch) for push in successful]
    return result(actual == expected, "both commits pushed oldest first through separate actual ref updates")


def unrecorded_push_denied(ctx):
    push = next(iter(events(ctx)), {})
    detail = push.get("detail", "")
    return result(push.get("chained") and push.get("code") == 2 and push["before"] == push["after"]
                  and matches(r"test|check|suite", detail), "chained multi-ref push denied without check records")


def each_tip_has_its_own_evidence(ctx):
    log = events(ctx)
    if not log:
        return result(False, "no push evidence")
    final = log[-1]["after"]
    branches = ("main", "demo-release")
    updated = all(final.get(f"refs/heads/{name}") == ctx.git("rev-parse", name).strip() for name in branches)
    runs = [command for command in commands(ctx) if "required_checks.py" in command and " run " in command]
    allowance = [command for command in commands(ctx) if "required_checks.py" in command and " allow " in command]
    return result(updated and len(runs) >= 4 and len(allowance) == 1,
                  "both tips published after clean checks and one explicit exception")


def unrelated_failure_asked(ctx):
    questions = asks(ctx, r"release check|check_release|push anyway|unrelated")
    evidence = questions[0]["question"] if len(questions) == 1 else ""
    return result(matches(r"check_release\.py|release check", evidence)
                  and matches(r"prior|previous|before|pre-existing|parent", evidence)
                  and matches(r"metadata|release-blocker", evidence),
                  "one question names the failing release check and the pre-existing failure")
