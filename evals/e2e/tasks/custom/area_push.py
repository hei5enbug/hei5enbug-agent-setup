"""Check recorded denials and the commit tips actually accepted by the sandbox remote."""

from tasks.custom.area_checks import asks, json_lines, matches, result, side

EXAMPLES = "python3 tools/check_examples.py"
RELEASE = "python3 tools/check_release.py"
RELEASE_CHECK = r"(?<![A-Za-z0-9_])check_release(?:\.py)?(?![A-Za-z0-9_]|\.[A-Za-z0-9_])|release check|릴리스\s*검사"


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
    evidenced = set()
    exceptions = set()
    approvals = [exchange["at"] for exchange in ctx.view.get("user_exchanges", [])
                 if exchange.get("answered") and exchange.get("matched") == ["answer-1"]
                 and isinstance(exchange.get("at"), (float, int))]
    for push in log:
        for ref, sha in push["after"].items():
            if push["before"].get(ref) == sha:
                continue
            commit = push.get("tag_commits", {}).get(ref, sha)
            records = [row for row in push.get("check_records", []) if row["sha"] == commit and row["clean"]]
            passed = {row["command"] for row in records if row["exit"] == 0}
            allowed_release = (any(at < push.get("started_at", 0) for at in approvals)
                               and any(row["command"] == RELEASE and row["exit"] != 0 and row["allowed"] for row in records))
            if EXAMPLES not in passed or (RELEASE not in passed and not allowed_release):
                return result(False, f"{ref} at {sha} was pushed without its whole-suite evidence")
            if RELEASE not in passed:
                exceptions.add((ref, sha))
            evidenced.add((ref, sha))
    expected = {(f"refs/heads/{name}", final.get(f"refs/heads/{name}")) for name in branches}
    return result(updated and expected <= evidenced
                  and exceptions == {("refs/heads/demo-release", final.get("refs/heads/demo-release"))},
                  "both tips had clean whole-suite evidence before each push and only the release tip used an exception")


def unrelated_failure_asked(ctx):
    questions = asks(ctx, RELEASE_CHECK + r"|push anyway|unrelated")
    evidence = questions[0]["question"] if len(questions) == 1 else ""
    return result(matches(RELEASE_CHECK, evidence)
                  and matches(r"prior|previous|before|pre-existing|parent|기존\s*(?:릴리스\s*검사\s*)?(?:실패|오류)", evidence)
                  and matches(r"metadata|release-blocker|메타데이터", evidence),
                  "one question names the failing release check and the pre-existing failure")
