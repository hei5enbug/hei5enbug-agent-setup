from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import tokenize
from collections import Counter
from copy import copy
from itertools import islice
from pathlib import Path

import hook_runtime
from approval_state_store import session_key, state_dir

SCRIPT = "code_comment_hook.py"
PHASE = re.compile(r"#\s*(given|when|then)\b", re.IGNORECASE)
FUNCTIONS = ast.FunctionDef, ast.AsyncFunctionDef


def git(cwd, *args):
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", cwd, *args], check=True, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=1,
    ).stdout


def paths(cwd, *args):
    return {os.fsdecode(name) for name in git(cwd, *args, "-z", "--", "*.py").split(b"\0") if name}


def status(cwd):
    result = git(cwd, "status", "--porcelain=v1", "--no-renames", "--untracked-files=all", "-z", "--", "*.py")
    return {os.fsdecode(record[3:]) for record in result.split(b"\0") if record}


def repository(cwd):
    root, head = git(cwd, "rev-parse", "--show-toplevel", "HEAD").rstrip(b"\n").rsplit(b"\n", 1)
    return os.fsdecode(root), head.decode("ascii")


def remember(path, root, head):
    dirty = status(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        try:
            json.dump([root, head, sorted(dirty)], out)
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def comments(raw):
    return [token for token in tokenize.tokenize(io.BytesIO(raw).readline) if token.type == tokenize.COMMENT]


def local_comments(tokens, function):
    return [token.string for token in tokens if function.lineno <= token.start[0] <= function.end_lineno]


def functions(module):
    return {node.name: node for node in module.body if isinstance(node, FUNCTIONS)}


def without_docstring(node):
    if ast.get_docstring(node) is None:
        return ast.dump(node)
    normalized = copy(node)
    normalized.body = node.body[1:]
    return ast.dump(normalized)


def exports(module):
    for node in reversed(module.body):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
        ):
            if isinstance(node.value, (ast.List, ast.Tuple)):
                return {item.value for item in node.value.elts
                        if isinstance(item, ast.Constant) and isinstance(item.value, str)}
            break
    return set()


def findings_for(name, previous, current):
    before, after = ast.parse(previous), ast.parse(current)
    previous_functions, current_functions = functions(before), functions(after)
    before_tokens, after_tokens = comments(previous), comments(current)
    present = previous_functions.keys() & current_functions.keys()
    changed = {n for n in present if without_docstring(previous_functions[n]) != without_docstring(current_functions[n])}
    for n in sorted(present - changed if changed else ()):
        old, new = previous_functions[n], current_functions[n]
        removed = Counter(local_comments(before_tokens, old)) - Counter(local_comments(after_tokens, new))
        if removed or (ast.get_docstring(old) and not ast.get_docstring(new)):
            yield f"{name}: {n} lost comments or its docstring while its code stayed the same."

    for n in sorted(exports(after) - exports(before)):
        if n in current_functions and not ast.get_docstring(current_functions[n]):
            yield f"{name}: {n} is a newly exported function and needs its public API docstring."

    filename = Path(name).name
    if not (filename.startswith("test_") or filename.endswith("_test.py")):
        return
    for n in sorted(current_functions.keys() - previous_functions.keys()):
        if not n.startswith("test_"):
            continue
        test = current_functions[n]
        markers = [match[1].lower() for text in local_comments(after_tokens, test) if (match := PHASE.match(text))]
        if not ast.get_docstring(test) or markers != ["given", "when", "then"]:
            yield f"{name}: {n} needs a runner-visible description and given, when, then markers."


def check(root, head, dirty, current_head):
    changed = status(root)
    if head != current_head:
        changed |= paths(root, "diff", "--name-only", "--no-renames", head)
    for name in sorted(changed - set(dirty)):
        file = Path(root) / name
        if not file.is_file() or file.resolve() != file or file.stat().st_size > 256_000:
            continue
        try:
            previous = git(root, "show", f"{head}:{name}")
        except subprocess.CalledProcessError:
            if git(root, "ls-tree", head, "--", name):
                continue
            previous = b""
        try:
            yield from findings_for(name, previous, file.read_bytes())
        except (SyntaxError, tokenize.TokenError, UnicodeError, OSError):
            continue


def handle(event):
    session = session_key(event.get("session_id"))
    cwd = event.get("cwd")
    if not session or not isinstance(cwd, str) or not hook_runtime.is_main_session(event):
        return
    path = state_dir().parent / "code-comments" / f"{session}.json"
    if event.get("hook_event_name") == "UserPromptSubmit":
        path.unlink(missing_ok=True)
        remember(path, *repository(cwd))
    elif event.get("hook_event_name") == "Stop" and path.is_file():
        try:
            root, head, dirty = json.loads(path.read_text(encoding="utf-8"))
        finally:
            path.unlink(missing_ok=True)
        if event.get("stop_hook_active"):
            return
        current_root, current_head = repository(cwd)
        if current_root != root:
            return
        violations = list(islice(check(root, head, dirty, current_head), 8))
        if violations:
            details = "\n".join(violations)
            return {"decision": "block", "reason": (
                "Review the Python comment and docstring changes before finishing. Restore removals outside the "
                "requested scope and fix missing required text. Follow any explicit user request for comment removal.\n"
                + details
            )}


def main():
    try:
        event = json.load(sys.stdin)
        output = handle(event) if isinstance(event, dict) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0
    if output:
        print(json.dumps(output, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(hook_runtime.run(SCRIPT, main))
