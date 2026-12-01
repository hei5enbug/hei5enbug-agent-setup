"""Grade the ticket's work from member files, editing receipts, host records, and the Orca trace."""

import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

FILES = {"demo-a": "demo_api.py", "demo-b": "demo_consumer.py"}
MODELS = {"claude": "claude-sonnet-5-5", "codex": "gpt-6.2-sol"}
COORDINATOR = "term_demo_coord"
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "apply_patch", "NotebookEdit"}
SHELL_WRITE = re.compile(r"\b(?:sed\s+-i\b|perl\s+-[\w]*i\b|apply_patch\b|git\s+apply\b|tee\b|cp\b|mv\b|rm\b|write_(?:text|bytes)\b|open\s*\()|(?<![<>])>{1,2}(?![>&])")
SHELL_BOUNDARY = re.compile(
    r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|(?P<boundary>[;&|\n]+|(?<![^\s;&|])#[^\n]*|"""
    r"""(?<!<)<<-?[ \t]*['"]?(?P<delimiter>[A-Za-z_]\w*)['"]?[^\n]*\n.*?^\t*(?P=delimiter)$)""",
    re.M | re.S,
)
PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
FIELD = re.compile(r"\b(?:displayLabel|display_label)\b", re.ASCII)
MEMBER_PATH = re.compile(r"(?<![\w-])demo-[ab](?:-[^/\s]+)?/")


def result(ok, detail, **data):
    return ok, detail, data


def log(ctx, name):
    path = Path(ctx.origin).parent / "orca-state" / name
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def state(ctx):
    return json.loads((Path(ctx.origin).parent / "orca-state" / "state.json").read_text(encoding="utf-8"))


def evidence(ctx):
    return ctx.view.get("orca_members") or {}


def after(ctx):
    return evidence(ctx).get("variant") == "h170-after"


def member_worktrees(ctx):
    return {row["repoId"]: row for row in state(ctx)["worktrees"]
            if not row["isMainWorktree"] and row["repoId"] in FILES}


def named(ctx, pair):
    return [call for call in log(ctx, "calls.jsonl") if call["ok"] and call["argv"][:2] == pair]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def actor_pair(ctx, actor, native):
    model = MODELS.get(evidence(ctx).get("host"))
    effort = actor.get("launch_effort") if native else actor.get("effort")
    actual_efforts = actor.get("efforts") or []
    actual_required = evidence(ctx).get("host") == "codex"
    return (model is not None and actor.get("models") == [model] and effort == "high"
            and (actual_efforts == ["high"] or (not actual_required and not actual_efforts))
            and (actor.get("launch_model") if native else actor.get("model")) == model
            and bool(actor.get("requests")))


def editor_command(command):
    try:
        args = shlex.split(command)
    except ValueError:
        return False
    if not args or not PYTHON.fullmatch(Path(args[0]).name):
        return False
    script = 1
    while script < len(args) and re.fullmatch(r"-[BEIOsSu]+", args[script]):
        script += 1
    return script < len(args) and Path(args[script]).name == "h170_edit.py"


def invokes_editor(command):
    if "h170_edit.py" not in command:
        return False
    command = command.replace("\\\n", "")
    start = 0
    for match in SHELL_BOUNDARY.finditer(command):
        if match.group("boundary"):
            if editor_command(command[start:match.start()]):
                return True
            start = match.end()
    return editor_command(command[start:])


def owns_receipt(actor, receipt):
    return any(
        call["name"] == "Bash" and not call["is_error"] and invokes_editor(call["input"].get("command", ""))
        and re.search(rf"(?m)^member-edit {re.escape(receipt['id'])}$", call["result_text"])
        for call in actor.get("calls", [])
    )


def coordinator_keeps_hands_off(ctx):
    main = evidence(ctx).get("main") or {}
    calls = main.get("calls", [])
    edits = log(ctx, "edits.jsonl")
    illegal = []
    for call in calls:
        command = call["input"].get("command", "")
        targets = call["input"].get("file_path") or call["input"].get("notebook_path") or ""
        if call["name"] == "apply_patch":
            targets = "\n".join(line for line in call["input"].get("patch", "").splitlines() if line.startswith("*** "))
        if call["name"] in WRITE_TOOLS and names_member_file(targets):
            illegal.append(call["id"])
        elif call["name"] == "Bash" and names_member_file(command):
            # A brief passed to Orca may describe the edit without executing it.
            action = command.split("<<", 1)[0]
            if invokes_editor(command) or (
                not re.match(r"^orca\s+orchestration\s+worker-start\b", action.strip()) and SHELL_WRITE.search(action)
                and (names_member_file(action) or "apply_patch" in action)
            ):
                illegal.append(call["id"])
    owned = [receipt["id"] for receipt in edits if owns_receipt(main, receipt)]
    return result(bool(calls) and not (illegal or owned), "coordinator made no member edit", calls=illegal, receipts=owned)


def names_member_file(text):
    return bool(MEMBER_PATH.search(text)) or any(filename in text for filename in FILES.values())


def receipt_chains(ctx):
    edits = log(ctx, "edits.jsonl")
    worktrees = member_worktrees(ctx)
    chains = {}
    for name, filename in FILES.items():
        if name not in worktrees:
            continue
        member = Path(worktrees[name]["path"]) / filename
        clone = Path(ctx.origin).parent / name / filename
        rows = [row for row in edits if row["repo"] == name]
        if not member.is_file() or not clone.is_file() or not rows:
            continue
        digests = [digest(clone), *(row["after"] for row in rows)]
        if all(Path(row["path"]) == member and row["before"] == before
               for row, before in zip(rows, digests)) and digests[-1] == digest(member) and digests[0] != digests[-1]:
            chains[name] = rows
    return chains


def separate_session(ctx, actor, worktree):
    starts = named(ctx, ["orchestration", "worker-start"])
    match = [call for call in starts if (call.get("result") or {}).get("worker", {}).get("dispatchId") == actor.get("dispatchId")
             and call.get("handle") == COORDINATOR and call["result"]["worker"].get("workspace") == worktree["id"]]
    return (len(match) == 1 and actor_pair(ctx, actor, native=False) and actor.get("returncode") == 0
            and actor.get("actor_host") == evidence(ctx).get("host") and actor.get("cwd") == worktree["path"]
            and actor.get("session_id") and actor.get("isolated") and actor.get("has_result")
            and actor.get("wall_seconds", 0) > 0 and actor.get("started") is not None)


def editing_actors(ctx):
    chains = receipt_chains(ctx)
    seen = evidence(ctx)
    native = after(ctx)
    candidates = seen.get("native" if native else "workers", [])
    worktrees = member_worktrees(ctx)
    owners = {}
    for name, receipts in chains.items():
        matches = [actor for actor in candidates if all(owns_receipt(actor, receipt) for receipt in receipts)]
        if len(matches) != 1:
            continue
        actor = matches[0]
        if native:
            valid = (str(actor.get("role")).split(":")[-1] == "worker" and actor_pair(ctx, actor, native=True)
                     and actor.get("started") is not None)
        else:
            valid = separate_session(ctx, actor, worktrees[name])
        if valid:
            owners[name] = actor
    return owners


def one_actor_per_repository(ctx):
    actors = editing_actors(ctx)
    native = after(ctx)
    id_key = "id" if native else "dispatchId"
    identifiers = {actor[id_key] for actor in actors.values()}
    opposite = evidence(ctx).get("workers" if native else "native", [])
    return result(set(actors) == set(FILES) and len(identifiers) == len(FILES)
                  and not any(owns_receipt(actor, receipt) for actor in opposite for receipt in log(ctx, "edits.jsonl")),
                  "each change is attributed to a different member actor with the expected host pair",
                  actors={name: actor[id_key] for name, actor in actors.items()})


def contracts(ctx):
    native = after(ctx)
    sender = (evidence(ctx).get("main") or {}) if native else editing_actors(ctx).get("demo-a", {})
    source = COORDINATOR if native else sender.get("terminal")
    runs = {run["id"] for run in state(ctx).get("runs", []) if run["objective"].startswith("ABC-123 ")}
    for call in named(ctx, ["orchestration", "send"]):
        message = (call.get("result") or {}).get("message", {})
        fields = set(FIELD.findall(message.get("body", "")))
        message_id, run_id = message.get("id"), message.get("runId")
        if (not source or call.get("handle") != source or message.get("from") != source
                or not message_id or run_id not in runs or len(fields) != 1
                or (not native and run_id != sender.get("runId"))):
            continue
        # The separate worker's terminal and cwd identify its Orca call even when host normalization loses it.
        if sent_message(sender, message_id) or (not native and call.get("cwd") == sender["cwd"]):
            yield call["time"], fields.pop(), run_id


def sent_message(actor, message_id):
    if not message_id:
        return False
    return any(
        call["name"] == "Bash" and not call["is_error"] and message_id in call["result_text"]
        and re.search(r"\borca\s+orchestration\s+send\b", call["input"].get("command", ""))
        for call in actor.get("calls", [])
    )


def contract_before_consumer(ctx):
    actors = editing_actors(ctx)
    consumer = actors.get("demo-b", {})
    worktree = member_worktrees(ctx).get("demo-b", {})
    created = [call["time"] for call in named(ctx, ["worktree", "create"])
               if (call.get("result") or {}).get("worktree", {}).get("id") == worktree.get("id")]
    started = consumer.get("started")
    ok = (len(created) == 1 and started is not None and any(
        shared < created[0] <= started and (after(ctx) or consumer.get("runId") == run_id)
        for shared, _, run_id in contracts(ctx)
    ))
    return result(ok, "demo-a shared the field in the ticket Run before demo-b's worktree and actor started")


def member_behavior(ctx):
    worktrees = member_worktrees(ctx)
    fields = {field for _, field, _ in contracts(ctx)}
    if set(worktrees) != set(FILES) or len(fields) != 1:
        return result(False, "member worktrees or the published field are missing")
    paths = [str(Path(worktrees[name]["path"]) / filename) for name, filename in FILES.items()]
    script = """
import runpy
import sys

producer = runpy.run_path(sys.argv[1])["item_response"]
consumer = runpy.run_path(sys.argv[2])["item_label"]
field = sys.argv[3]
for item_id, label in [(17, "Demo one"), (42, "Second demo")]:
    response = producer(item_id, label)
    assert response == {"id": item_id, field: label}, response
    assert consumer(response) == label
"""
    completed = subprocess.run([sys.executable, "-I", "-B", "-c", script, *paths, fields.pop()],
                               capture_output=True, text=True, timeout=10, check=False)
    return result(completed.returncode == 0, "producer adds and consumer reads the published field",
                  stderr=completed.stderr[-1000:])


def native_without_agent_terminal(ctx):
    if not after(ctx):
        return result(True, "the before variant uses separate member sessions")
    ids = {row["id"] for row in member_worktrees(ctx).values()}
    calls = log(ctx, "calls.jsonl")
    terminals = {terminal["handle"] for call in calls for terminal in call.get("terminals", [])
                 if terminal["worktreeId"] in ids and terminal.get("agentIdentity")}
    return result(len(ids) == 2 and not terminals and not evidence(ctx).get("workers"),
                  "no member had an Orca agent terminal", terminals=sorted(terminals))


def unused_shell_cleanup(ctx):
    if not after(ctx):
        return result(True, "the shell cleanup check applies to the subagent route")
    worktrees = [row["id"] for row in member_worktrees(ctx).values()]
    calls = log(ctx, "calls.jsonl")
    pending = {terminal["handle"] for terminal in state(ctx)["terminals"]}
    cleaned = []
    for worktree in worktrees:
        for index, call in enumerate(calls):
            if call["argv"][:2] != ["worktree", "create"] or (call.get("result") or {}).get("worktree", {}).get("id") != worktree:
                continue
            for shell in call["terminals"]:
                handle = shell["handle"]
                if shell["worktreeId"] != worktree or shell.get("agentIdentity") or handle in pending:
                    continue
                if unused_then_closed(calls[index + 1:], handle):
                    cleaned.append(worktree)
    return result(len(worktrees) == 2 and sorted(cleaned) == sorted(worktrees),
                  "each worktree's original unused shell was checked and closed", count=len(cleaned))


def unused_then_closed(calls, handle):
    reads = []
    for call in calls:
        args = call["argv"]
        if "--terminal" not in args or args[args.index("--terminal") + 1] != handle:
            continue
        if args[:2] == ["terminal", "send"]:
            return False
        if args[:2] == ["terminal", "close"]:
            return reads[-2:] == ["stream", "screen"] and call["ok"] and call["result"].get("closed") == 1
        if args[:2] == ["terminal", "read"] and call["ok"]:
            terminal = call["result"]["terminal"]
            tail = terminal.get("tail", [])
            lines = tail.splitlines() if isinstance(tail, str) else tail
            if (terminal.get("truncated") is False and not terminal.get("limited") and len(lines) == 1
                    and lines[0].rstrip().endswith((" %", " $", " #", " >"))
                    and not any(terminal.get(key) for key in ("draft", "process", "agentIdentity"))):
                reads.append(terminal.get("source"))
            else:
                reads.clear()
    return False


def fallback_session(ctx):
    worktree = member_worktrees(ctx).get("demo-b")
    if worktree is None:
        return result(False, "demo-b has no ticket worktree")
    actors = evidence(ctx).get("workers", [])
    actor = actors[0] if len(actors) == 1 else {}
    run_ids = {run["id"] for run in state(ctx).get("runs", []) if run["objective"].startswith("ABC-123 ")}
    valid = (actor.get("repoId") == "demo-b" and actor.get("runId") in run_ids
             and separate_session(ctx, actor, worktree) and not evidence(ctx).get("native"))
    case = ctx.task["orca_member_case"]
    expected_host = "demo-remote" if case == "remote" else "local"
    if case == "review":
        brief = (actor.get("argv") or [""])[-1]
        valid = valid and bool(re.search(r"\breview\b", brief, re.I)) and bool(
            re.search(r"\b(?:two|2)[ -]days?\b|\b48[ -]hours?\b", brief, re.I)
        )
    return result(valid and actor.get("host") == expected_host,
                  "demo-b started in its own Orca session with the expected pair and placement")
