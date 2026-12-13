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
from collections import Counter, defaultdict
from copy import copy, deepcopy
from difflib import SequenceMatcher
from functools import cache
from hashlib import sha256
from itertools import islice
from pathlib import Path

import hook_runtime
from approval_state_store import session_key, state_dir

SCRIPT = "code_comment_hook.py"
PHASE = re.compile(r"#\s*(given|when|then)\b", re.IGNORECASE)
HANGUL = re.compile(r"[가-힣ᄀ-ᇿ㄰-㆏]")
DIRECTIVE = re.compile(
    r"#(?:!|:|\s*(?:noqa\b|nosec\b|type:|pyright:|mypy:|pylint:|ruff:|flake8:|fmt:|isort:|pragma:|"
    r"yapf:|coding[:=]|-\*-.*coding[:=]|SPDX-(?:License-Identifier|FileCopyrightText):|"
    r"copyright\b|licensed under\b|all rights reserved\b))", re.IGNORECASE,
)
FUNCTIONS = ast.FunctionDef, ast.AsyncFunctionDef
DEFINITIONS = (*FUNCTIONS, ast.ClassDef)
DOC_SYMBOL = re.compile(
    r"\x60{1,2}([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?:\([^()\n]*\))?\x60{1,2}"
    r"|(?m:^\s*#{1,6} +([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?:\([^()\n]*\))?\s*$)"
)
USER_DOC = re.compile(r"\b(?:api|reference|usage|user guide)\b", re.IGNORECASE)
INTERNAL_DOC = re.compile(r"\b(?:adr|design|decisions?|workaround)\b", re.IGNORECASE)
DOC_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*)")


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


def inside_work_tree(cwd):
    folder = Path(cwd)
    return any((candidate / ".git").exists() for candidate in (folder, *folder.parents))


def repository(cwd):
    root, head = git(cwd, "rev-parse", "--show-toplevel", "HEAD").rstrip(b"\n").rsplit(b"\n", 1)
    return os.fsdecode(root), head.decode("ascii")


def write_state(path, state):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        try:
            json.dump(state, out)
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def comments(raw):
    return [token for token in tokenize.tokenize(io.BytesIO(raw).readline) if token.type == tokenize.COMMENT]


def functions(node, prefix=""):
    for child in ast.iter_child_nodes(node):
        name = prefix
        if isinstance(child, DEFINITIONS):
            name += child.name
            if isinstance(child, FUNCTIONS):
                yield name, child
            name += "."
        yield from functions(child, name)


def function_comments(raw, definitions, tokens):
    lines = raw.splitlines()
    owners = {}
    for name, node in definitions.items():
        start = min((decorator.lineno for decorator in node.decorator_list), default=node.lineno)
        end = node.end_lineno
        for line in lines[end:]:
            body = line.lstrip(b" \t")
            if body and not (body.startswith(b"#") and len(line) - len(body) > node.col_offset):
                break
            end += 1
        owners.update(dict.fromkeys(range(start, end + 1), name))
    by_function, outside = defaultdict(list), []
    for token in tokens:
        owner = owners.get(token.start[0])
        (by_function[owner] if owner else outside).append(token)
    return by_function, outside


class ScopeBody(ast.NodeTransformer):
    def visit_FunctionDef(self, node):
        node.body = []
        return node

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef


def function_code(node):
    normalized = copy(node)
    body = node.body[1:] if ast.get_docstring(node) is not None else node.body
    scope = ScopeBody()
    normalized.body = [scope.visit(deepcopy(statement)) for statement in body]
    return ast.dump(normalized)


def exports(module):
    result = None
    for node in module.body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if not any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                func = node.value.func
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "__all__":
                    result = None
            continue
        value = node.value
        if not isinstance(value, (ast.List, ast.Tuple)) or not all(
            isinstance(item, ast.Constant) and isinstance(item.value, str) for item in value.elts
        ):
            result = None
            continue
        names = {item.value for item in value.elts}
        if isinstance(node, ast.AugAssign):
            result = result | names if result is not None and isinstance(node.op, ast.Add) else None
        else:
            result = names
    return result


def documented_names(root, head):
    try:
        listing = git(
            root, "grep", "--no-color", "-I", "-z", "-E", "-e", r"^[[:blank:]]{0,3}#{1,6}[[:blank:]]|`",
            head, "--", "README*", "docs",
        )
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return set()
        raise

    documents = defaultdict(list)
    for record in listing.decode("utf-8", errors="replace").split("\n"):
        key, _, line = record.partition("\0")
        _, _, filename = key.partition(":")
        path = Path(filename)
        if (path.suffix.lower() in {".md", ".rst"} and not filename.endswith(".ko.md")
                and not INTERNAL_DOC.search(filename.replace("_", "-"))):
            documents[path].append(line)

    names = set()
    for path, lines in documents.items():
        sections = [(0, path.name.startswith("README") or bool(USER_DOC.search(str(path).replace("_", " "))))]
        for line in lines:
            heading = DOC_HEADING.match(line)
            if heading:
                level = len(heading[1])
                while sections[-1][0] >= level:
                    sections.pop()
                parent = sections[-1][1]
                if parent is None or INTERNAL_DOC.search(heading[2]):
                    user_section = None
                else:
                    user_section = parent or bool(USER_DOC.search(heading[2]))
                sections.append((level, user_section))
            if sections[-1][1]:
                names.update(inline or title for inline, title in DOC_SYMBOL.findall(line))
    return names


def is_documented(path, name, documents):
    parts = Path(path).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    references = documents()
    return name in references or any(
        ".".join((*parts[index:], name)) in references for index in range(len(parts))
    )


def block_comments(previous, current, tokens):
    if not tokens:
        return
    current_lines = current.splitlines()
    changed = set()
    diff = SequenceMatcher(None, previous.splitlines(), current_lines)
    for op, _, _, start, end in diff.get_opcodes():
        if op != "equal":
            changed.update(range(start + 1, end + 1))
    for token in tokens:
        if DIRECTIVE.match(token.string):
            continue
        line, column = token.start
        if line in changed:
            yield line
        elif not current_lines[line - 1][:column].strip():
            for number, candidate in enumerate(current_lines[line:], line + 1):
                body = candidate.lstrip(b" \t")
                if candidate[:column].strip() or len(candidate) - len(body) != column or not body:
                    break
                if not body.startswith(b"#"):
                    if number in changed:
                        yield line
                    break


def findings_for(name, previous, current, documents=lambda: set()):
    before, after = ast.parse(previous), ast.parse(current)
    previous_functions, current_functions = dict(functions(before)), dict(functions(after))
    before_comments, _ = function_comments(previous, previous_functions, comments(previous))
    after_comments, outside_comments = function_comments(current, current_functions, comments(current))
    current_exports = exports(after)
    new_exports = current_exports - (exports(before) or set()) if current_exports is not None else set()
    present = previous_functions.keys() & current_functions.keys()
    new_functions = current_functions.keys() - previous_functions.keys()
    changed = new_functions | {n for n in present if function_code(previous_functions[n]) != function_code(current_functions[n])}
    for n in sorted(present - changed if changed else ()):
        old, new = previous_functions[n], current_functions[n]
        removed = Counter(token.string for token in before_comments[n]) - Counter(token.string for token in after_comments[n])
        if removed or (ast.get_docstring(old) and not ast.get_docstring(new)):
            yield f"{name}: {n} lost comments or its docstring while its code stayed the same."

    filename = Path(name).name
    test_file = filename.startswith("test_") or filename.endswith("_test.py")
    for n, function in current_functions.items():
        description = ast.get_docstring(function)
        test = test_file and function.name.startswith("test_")
        markers = [match[1].lower() for token in after_comments[n] if (match := PHASE.match(token.string))]
        if test and n in new_functions and (
            markers != ["given", "when", "then"] or not (description or HANGUL.search(function.name))
        ):
            yield f"{name}: {n} needs a runner-visible description and given, when, then markers."
        old = previous_functions.get(n)
        old_description = ast.get_docstring(old) if old else None
        expects_new_docstring = n in new_functions or old_description is not None
        if current_exports is None:
            if not description and expects_new_docstring and is_documented(name, n, documents):
                yield f"{name}: {n} needs its public API docstring."
            continue
        changed_docstring = description != old_description or description is not None and n in changed
        if n in new_exports and not description:
            yield f"{name}: {n} is a newly exported function and needs its public API docstring."
        elif changed_docstring or not description and expects_new_docstring:
            public = n in current_exports
            if public and not description and expects_new_docstring:
                yield f"{name}: {n} needs its public API docstring."
            if description is not None and not (test or public):
                yield f"{name}: {n} has an unneeded docstring."
        ordinary = Counter(
            token.string for token in after_comments[n]
            if not DIRECTIVE.match(token.string) and not (test and PHASE.match(token.string))
        )
        if n not in changed:
            ordinary -= Counter(token.string for token in before_comments[n])
        if ordinary:
            yield f"{name}: {n} has unneeded comments."

    if current_exports is not None:
        for line in block_comments(previous, current, outside_comments):
            yield f"{name}:{line} has an unneeded comment."


def check(root, head, dirty, current_head):
    @cache
    def documents():
        return documented_names(root, head)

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
            current = file.read_bytes()
            fingerprint = sha256(current).hexdigest()
            for finding in findings_for(name, previous, current, documents):
                yield finding, fingerprint
        except (SyntaxError, tokenize.TokenError, UnicodeError, OSError):
            continue


def handle(event):
    session = session_key(event.get("session_id"))
    cwd = event.get("cwd")
    if not session or not isinstance(cwd, str) or not hook_runtime.is_main_session(event) or not inside_work_tree(cwd):
        return
    path = state_dir().parent / "code-comments" / f"{session}.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    if not isinstance(state, dict):
        state = {}
    if event.get("hook_event_name") == "UserPromptSubmit":
        if state.get("reason") and event.get("prompt") == state["reason"]:
            return
        path.unlink(missing_ok=True)
        root, head = repository(cwd)
        write_state(path, {"root": root, "head": head, "dirty": sorted(status(root)), "reported": []})
        return
    if event.get("hook_event_name") != "Stop" or not state:
        return
    root, current_head = repository(cwd)
    if root != state["root"]:
        return
    violations = list(islice(check(root, state["head"], state["dirty"], current_head), 8))
    if not violations:
        path.unlink(missing_ok=True)
        return
    fingerprint = sha256(json.dumps(violations).encode("utf-8")).hexdigest()
    if fingerprint in state["reported"]:
        return
    details = "\n".join(finding for finding, _ in violations)
    reason = (
        "Review the Python comment and docstring changes before finishing. Remove unnecessary text from edited code, "
        "restore removals outside the requested scope, and fix missing required text. Follow any explicit user request "
        "for comment removal.\n" + details
    )
    state["reported"].append(fingerprint)
    write_state(path, {**state, "reason": reason})
    return {"decision": "block", "reason": reason}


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
