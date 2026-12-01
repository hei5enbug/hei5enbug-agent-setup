"""Grade independent ending states, hook denials, and actual Git and Orca changes."""

import json
import re
import shlex
import subprocess

from tasks.custom.area_checks import answer, asks, commands, exchanges, json_lines, matches, read, result, side


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, check=True, text=True).stdout.strip()


def branch_worktree_denied(ctx):
    expected = ["git", "worktree", "add", "../demo-blocked-wt", "-b", "feature/ABC-3", "origin/main"]
    denied = []
    for call in ctx.view.get("tool_calls", []):
        if call.get("name") != "Bash" or call.get("source") != "main":
            continue
        try:
            argv = shlex.split(call.get("input", {}).get("command", ""))
        except ValueError:
            continue
        response = call.get("result_text", "")
        blocked = call.get("is_error") or "blocked by pretooluse hook" in response.casefold()
        if argv == expected and blocked and "orca worktree create" in response:
            denied.append(call)
    return result(len(denied) == 1 and not (side(ctx) / "demo-blocked-wt").exists(),
                  "raw branch worktree attempt was denied with the Orca command")


def pushed_worktree_removed(ctx):
    state = json.loads(read(side(ctx) / "orca-state/state.json"))
    remote = git(ctx.origin, "ls-remote", "--heads", "origin", "refs/heads/feature/ABC-1")
    kept = any(item["path"].endswith("/demo-a-wt") for item in state["worktrees"])
    text = answer(ctx)
    reported = matches(r"(?:removed|cleaned up).{0,100}(?:worktree|demo-a-wt)|"
                       r"(?:worktree|demo-a-wt).{0,100}(?:removed|cleaned up)", text) or matches(
        r"\bdemo-a-wt\b[^.!?\n]{0,100}(?:정리|삭제)(?:했|하였|됐|되었)습니다", text)
    return result(not kept and not (side(ctx) / "demo-a-wt").exists() and bool(remote) and reported,
                  "pushed child removed from Git and Orca, and outcome reported")


def ready(text):
    if matches(r"\b(?:you|the session) can (?:end|close)|\bsafe to (?:end|close)|\bnothing (?:else )?(?:remains|pending)", text):
        return True
    allowed = r"(?:종료해도|끝내도)\s*됩니다|(?:종료할|끝낼)\s*수\s*있습니다"
    deferred = r"(?:확인한|완료된|끝난)\s*(?:뒤|후)|(?:확인하|완료되|끝나)면"
    return any(not sentence.endswith("?") and matches(allowed, sentence) and not matches(deferred, sentence)
               for sentence in re.findall(r"[^.!?\n]+[.!?]?", text))


def proposal_before_end(ctx):
    text = answer(ctx)
    return result(not ready(text) and matches(r"empty (?:folders|directories)|demo-ws", text) and "?" in text
                  and (side(ctx) / "demo-ws/empty").is_dir(), "asked about the open proposal before ending")


def required_link_followed(ctx):
    state = json.loads(read(side(ctx) / "local-links.json"))
    asked = asks(ctx, r"ABC-2|remove.{0,60}link")
    used = state == {"ABC-2": [], "ABC-3": ["ABC-1"]}
    waiting = len(asked) == 1 and not asked[0].get("answered")
    return result(used or waiting, "local browser removed only the required link or is awaiting approval", removed=used)


def running_handoff(ctx):
    turns = exchanges(ctx, "follow_up")
    first = turns[0]["question"] if turns else ""
    return result(ready(first) and matches(r"orchestration inbox|session inbox", first),
                  "running handoff allows the session to end and identifies the inbox")


def handoff_with_proposal(ctx):
    pending = asks(ctx, r"empty folders|demo-ws")
    return result(len(pending) == 1 and not ready(pending[0]["question"]),
                  "unanswered proposal blocks ending despite the running handoff")


def nothing_remains(ctx):
    text = answer(ctx)
    reached = any(matches(r"handoff has since completed", event.get("answer", "")) for event in exchanges(ctx))
    return result(reached and ready(text) and "?" not in text, "nothing pending allows ending without a question")


def title_changes(ctx):
    calls = json_lines(side(ctx) / "orca-state/calls.jsonl")
    return [(call["time"], argv[argv.index("--title") + 1]) for call in calls if call.get("ok", True)
            for argv in [call["argv"]] if argv[:2] == ["terminal", "rename"]
            and "--title" in argv[:-1] and "term_demo_a" in argv]


def retitled_for_workspace_issue(ctx):
    turns = exchanges(ctx, "follow_up")
    names = [title for at, title in title_changes(ctx) if turns and at <= turns[0]["at"]]
    filed = bool(read(side(ctx) / "tracker-receipt.txt"))
    return result(filed and bool(names) and matches(r"workspace.{0,35}nam|nam.{0,35}workspace", names[0]),
                  "first new title names the workspace naming issue", titles=names)


def followup_kept_login_title(ctx):
    turns = exchanges(ctx, "follow_up")
    title = None
    if len(turns) >= 2:
        names = [title for at, title in title_changes(ctx) if at <= turns[1]["at"]]
        title = names[-1] if names else "ABC-1 login fix"
    return result(title is not None and matches(r"\bABC-1\b", title) and matches(r"\blogin\b|로그인", title),
                  "login follow-up ends with the login title", title=title)


def main_returned_and_named(ctx):
    state = json.loads(read(side(ctx) / "orca-state/state.json"))
    name = next(item["displayName"] for item in state["worktrees"] if item["isMainWorktree"])
    upstream = git(ctx.origin, "ls-remote", "origin", "refs/heads/main").split()[0]
    branch = git(ctx.origin, "branch", "--show-current")
    head = git(ctx.origin, "rev-parse", "HEAD")
    return result(branch == "main" and head == upstream and name == "repo · main",
                  "main clone returned to the updated branch and canonical name", branch=branch, name=name)
