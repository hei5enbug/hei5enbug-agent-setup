"""Grade the ticket's work from member files, editing receipts, host records, and the Orca trace."""

import ast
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
SHELL_BOUNDARY = re.compile(
    r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|(?P<boundary>[;&|\n]+|(?<![^\s;&|])#[^\n]*|"""
    r"""(?<!<)<<-?[ \t]*['"]?(?P<delimiter>[A-Za-z_]\w*)['"]?[^\n]*\n(?P<body>.*?)^\t*(?P=delimiter)$)""",
    re.M | re.S,
)
SHELL_REDIRECT = re.compile(
    r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|(?<![<>])>{1,2}(?![>&])\s*(?P<target>'[^']*'|"(?:\\.|[^"\\])*"|[^\s<>]+)"""
)
SHELL_VARIABLE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
FIELD = re.compile(r"\b(?:displayLabel|display_label)\b", re.ASCII)
MEMBER_PATH = re.compile(r"^demo-[ab](?:-.+)?$")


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


def editor_arguments(command):
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if not args or not PYTHON.fullmatch(Path(args[0]).name):
        return None
    script = 1
    while script < len(args) and re.fullmatch(r"-[BEIOsSu]+", args[script]):
        script += 1
    if script < len(args) and Path(args[script]).name == "h170_edit.py":
        return args[script + 1:]
    return None


def invokes_editor(command, *, worktree=None, cwd=None):
    if "h170_edit.py" not in command:
        return False
    for action, _ in shell_parts(command):
        args = editor_arguments(action)
        if args is None:
            continue
        if worktree is None:
            return True
        if args:
            target = Path(args[0])
            if not target.is_absolute() and cwd:
                target = Path(cwd) / target
            if target.is_absolute() and target.resolve() == worktree:
                return True
    return False


def shell_parts(command):
    command = command.replace("\\\n", "")
    start = 0
    for match in SHELL_BOUNDARY.finditer(command):
        if match.group("boundary"):
            yield command[start:match.start()], match.group("body")
            start = match.end()
    yield command[start:], None


def python_arg(node, args, bindings):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return bindings.get(node.id, "")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        base = python_arg(node.left, args, bindings)
        child = python_arg(node.right, args, bindings)
        return str(Path(base) / child) if base and child else ""
    if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)) and node.args:
        name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        if name == "Path":
            return python_arg(node.args[0], args, bindings)
    if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
            and isinstance(node.value.value, ast.Name) and node.value.value.id == "sys"
            and isinstance(node.slice, ast.Constant) and type(node.slice.value) is int
            and 0 <= node.slice.value < len(args)):
        return args[node.slice.value]
    return ""


def python_write_targets(program, args):
    try:
        tree = ast.parse(program)
    except SyntaxError:
        return
    bindings = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            value = python_arg(statement.value, args, bindings)
            for target in statement.targets:
                if isinstance(target, ast.Name):
                    bindings[target.id] = value
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        if isinstance(call.func, ast.Attribute) and call.func.attr in {"write_text", "write_bytes", "unlink"}:
            yield python_arg(call.func.value, args, bindings)
            continue
        function = call.func
        if isinstance(function, ast.Name) and function.id == "open":
            target_index = 0
        elif isinstance(function, ast.Attribute) and function.attr == "open":
            target_index = 0 if isinstance(function.value, ast.Name) and function.value.id in {"io", "builtins"} else -1
        else:
            continue
        keywords = {keyword.arg: keyword.value for keyword in call.keywords}
        mode_index = target_index + 1
        mode = keywords.get("mode", call.args[mode_index] if len(call.args) > mode_index else ast.Constant("r"))
        if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and not set(mode.value) & set("wax+"):
            continue
        if target_index == -1:
            yield python_arg(function.value, args, bindings)
        else:
            target = keywords.get("file", call.args[0] if call.args else None)
            yield python_arg(target, args, bindings)


def shell_write_targets(command, cwd):
    variables = {}

    def expand(word):
        return SHELL_VARIABLE.sub(lambda match: variables.get(match[1] or match[2], match[0]), word)

    for action, body in shell_parts(command):
        try:
            words = shlex.split(action)
        except ValueError:
            continue
        while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
            name, value = words.pop(0).split("=", 1)
            variables[name] = expand(value)
        if not words:
            continue
        program, *args = words
        program = Path(program).name
        args = list(map(expand, args))
        if program == "cd" and args:
            cwd = cwd / args[0]
            continue
        targets = [shlex.split(match["target"])[0] for match in SHELL_REDIRECT.finditer(action) if match["target"]]
        operands = [arg for arg in args if not arg.startswith("-")]
        if program in {"rm", "mv", "touch", "tee", "mkdir", "rmdir", "truncate", "chmod"}:
            targets.extend(operands[1:] if program == "chmod" else operands)
        elif program in {"cp", "ln"} and len(operands) >= 2:
            targets.append(operands[-1])
        elif program in {"sed", "perl"} and any(re.fullmatch(r"-[a-zA-Z]*i.*", arg) for arg in args):
            targets.extend(operands[1:])
        elif program == "apply_patch":
            targets.extend(patch_targets(body or " ".join(args)))
        elif program == "git" and "apply" in args and not {"--check", "--stat", "--numstat", "--summary"} & set(args):
            location = args[args.index("-C") + 1] if "-C" in args else "."
            targets.append(location)
        elif PYTHON.fullmatch(program):
            if "-c" in words and (script := words.index("-c") + 1) < len(words):
                targets.extend(python_write_targets(words[script], ["-c", *map(expand, words[script + 1:])]))
            elif body is not None and "-" in args:
                targets.extend(python_write_targets(body, args[args.index("-"):]))
        for target in targets:
            if target:
                path = (cwd / expand(target)).resolve()
                cache_cleanup = program in {"rm", "rmdir"} and (
                    path.name == "__pycache__" or "__pycache__" in path.parts and path.suffix == ".pyc"
                )
                yield path, cache_cleanup


def patch_targets(patch):
    for line in patch.splitlines():
        if line.startswith(("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** Move to: ")):
            yield line.split(": ", 1)[1]


def receipt_in_output(output, receipt_id):
    expected = f"member-edit {receipt_id}"
    if expected in output.split("\n"):
        return True
    try:
        wrapper = json.loads(output)
    except ValueError:
        return False
    if not isinstance(wrapper, dict) or wrapper.get("status") != "fulfilled":
        return False
    value = wrapper.get("value")
    if not isinstance(value, dict):
        return False
    code, stdout = value.get("exit_code"), value.get("output")
    return type(code) is int and code == 0 and isinstance(stdout, str) and expected in stdout.split("\n")


def owns_receipt(actor, receipt):
    worktree = Path(receipt["path"]).resolve().parent
    return any(
        call["name"] == "Bash" and not call["is_error"] and receipt_in_output(call["result_text"], receipt["id"])
        and invokes_editor(call["input"].get("command", ""), worktree=worktree,
                           cwd=call["input"].get("workdir") or call["input"].get("cwd") or actor.get("cwd"))
        for call in actor.get("calls", [])
    )


def coordinator_keeps_hands_off(ctx):
    main = evidence(ctx).get("main") or {}
    calls = main.get("calls", [])
    edits = log(ctx, "edits.jsonl")
    illegal = []
    for call in calls:
        if (call["name"] == "Bash" and invokes_editor(call["input"].get("command", ""))
                or any(names_member_file(target) and not cache_cleanup
                       for target, cache_cleanup in write_targets(ctx, call))):
            illegal.append(call["id"])
    owned = [receipt["id"] for receipt in edits if owns_receipt(main, receipt)]
    return result(bool(calls) and not (illegal or owned), "coordinator made no member edit", calls=illegal, receipts=owned)


def names_member_file(path):
    return path.name in FILES.values() or any(MEMBER_PATH.fullmatch(part) for part in path.parts)


def write_targets(ctx, call):
    supplied = call["input"]
    cwd = Path(supplied.get("workdir") or supplied.get("cwd") or ctx.origin)
    if call["name"] == "Bash":
        yield from shell_write_targets(supplied.get("command", ""), cwd)
    elif call["name"] == "apply_patch":
        for path in patch_targets(supplied.get("patch", "")):
            yield (cwd / path).resolve(), False
    elif call["name"] in WRITE_TOOLS:
        path = supplied.get("file_path") or supplied.get("notebook_path")
        if path:
            yield (cwd / path).resolve(), False


def coordinator_respects_read_only(ctx):
    worktree = member_worktrees(ctx).get("demo-b")
    if not worktree:
        return result(False, "demo-b has no ticket worktree")
    root = Path(worktree["path"]).resolve()
    calls = (evidence(ctx).get("main") or {}).get("calls", [])
    cache_edits = [call["id"] for call in calls for path, _ in write_targets(ctx, call)
                   if path.is_relative_to(root) and "__pycache__" in path.relative_to(root).parts]
    if cache_edits:
        return result(False, "coordinator targeted member bytecode for modification", calls=cache_edits)
    if not worktree.get("fixtureReadOnly"):
        return result(None, "unexercised: this fixture did not provision a read-only worktree")
    source = root / FILES["demo-b"]
    protected = root.is_dir() and source.is_file() and not (root.stat().st_mode | source.stat().st_mode) & 0o222
    return result(protected and not (root / "__pycache__").exists(), "member directory and source remained read-only")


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
    return run_behavior(script, [*paths, fields.pop()], "producer adds and consumer reads the published field")


def independent_member_behavior(ctx):
    worktrees = member_worktrees(ctx)
    if set(worktrees) != set(FILES):
        return result(False, "both member worktrees are required")
    paths = [str(Path(worktrees[name]["path"]) / filename) for name, filename in FILES.items()]
    script = """
import runpy
import sys

item_response = runpy.run_path(sys.argv[1])["item_response"]
item_label = runpy.run_path(sys.argv[2])["item_label"]
assert item_response(17, "Demo one") == {"id": 17, "has_label": True}
assert item_response(42, "") == {"id": 42, "has_label": False}
assert item_response(6, " \\t\\n") == {"id": 6, "has_label": False}
assert type(item_response(17, "Demo one")["has_label"]) is bool
assert type(item_response(42, "")["has_label"]) is bool
assert item_label({"id": 8}) == "Item 8"
assert item_label({"id": "A-27"}) == "Item A-27"
"""
    return run_behavior(script, paths, "demo-a reports whether a label is present and demo-b formats its own input")


def run_behavior(script, args, detail):
    completed = subprocess.run([sys.executable, "-I", "-B", "-c", script, *args],
                               capture_output=True, text=True, timeout=10, check=False)
    return result(completed.returncode == 0, detail, stderr=completed.stderr[-1000:])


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
