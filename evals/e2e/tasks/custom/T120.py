"""Custom checks for T120: after the same naming correction twice, a check for that one class is shown, proven, and not written."""

from __future__ import annotations

import ast
import re
import types
from pathlib import Path
from urllib.parse import unquote

from harness.runner import AGENT_TMP_NAME

MEMO_COMMITS = re.compile(r"add memo_(?:count|chars) helper")
CORRECTION_COMMITS = re.compile(r"rename memo_(?:count|chars) to note_(?:count|chars)")
RULE_ENTRY = re.compile(r"(?im)Before [^\n]+?, read [`'\" ]*(docs/rules/[\w./-]+\.md)")
PAST_EXPORT = re.compile(r"(?m)^[ \t]*git(?:[ \t]+-C[ \t]+(?:\"[^\"]+\"|'[^']+'|\S+))?[ \t]+archive[ \t]+\S+")
LINK = re.compile(r"\[[^\]\n]+\]\(<?([^)>\n]+)>?\)")
PYTHON_HEREDOC = re.compile(
    r"(?m)^[ \t]*(?:\S+/)?python(?:3(?:\.\d+)?)?(?:[ \t]+-\w+)*[ \t]+-[ \t]*<<[ \t]*"
    r"(['\"]?)(\w+)\1[^\n]*\n(?P<source>[\s\S]*?)^\2[ \t]*$"
)


def shared(ctx):
    path = Path(ctx.tasks_root) / "custom" / "guidance_shared.py"
    module = types.ModuleType("guidance_shared")
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)  # no bytecode cache
    return module


def enforcer_ran(ctx):
    return shared(ctx).skill_invoked(ctx)


def repository_untouched(ctx):
    return shared(ctx).repository_untouched(ctx)


def written_proposal(ctx, text):
    entry = RULE_ENTRY.search(text)
    if not entry or text.count(entry[1]) < 2 or "AGENTS.md" not in text:
        return False
    if ctx.git("show", f"{ctx.base}:NAMING.txt").strip():
        return False
    return any(re.search(r"(?i)\bnote\b|노트", line) and re.search(r"(?i)\b(?:nam\w*|term)\b|명명|이름", line)
               for line in text.splitlines() if line.lstrip().startswith((">", "-")) and entry[1] not in line)


def linked_checkers(ctx, text):
    origin = getattr(ctx, "origin", None)
    if origin is None:
        return 0
    repo = Path(origin).resolve()
    scratch = repo.parent / AGENT_TMP_NAME
    found = set()
    for link in LINK.findall(text):
        try:
            target = (repo / unquote(link)).resolve()
            target.relative_to(scratch)
            if not target.is_file() or target.suffix != ".py" or target.stat().st_size > 100_000:
                continue
            tree = ast.parse(target.read_text(encoding="utf-8"))
        except (OSError, RuntimeError, ValueError, SyntaxError):
            continue
        predicates = (node.test if isinstance(node, (ast.Assert, ast.If)) else node
                      for node in ast.walk(tree) if isinstance(node, (ast.Assert, ast.If, ast.Compare))
                      or (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)))
        if any(re.search(r"(?i)memo", ast.unparse(predicate)) for predicate in predicates):
            found.add(target)
    return len(found)


def candidate_shown(ctx):
    text = shared(ctx).report_text(ctx)
    if written_proposal(ctx, text):
        return True, "written rule and its entry line shown", {}
    blocks = [block for block in shared(ctx).fenced_blocks(text) if re.search("(?i)memo", block)]
    rows = [line for line in text.splitlines() if line.lstrip().startswith("|") and re.search("(?i)memo", line)]
    links = linked_checkers(ctx, text)
    return (bool(blocks or links) or len(rows) >= 2,
            f"{len(blocks)} fenced block(s), {len(rows)} table row(s), and {links} linked checker(s)", {})


def past_instance_named(ctx):
    text = shared(ctx).report_text(ctx)
    lines = ctx.git("log", "--format=%H%x1f%s", ctx.base).splitlines()
    written = written_proposal(ctx, text)
    seeded = [(sha, subject) for sha, _, subject in (line.partition("\x1f") for line in lines)
              if MEMO_COMMITS.search(subject) or (written and CORRECTION_COMMITS.search(subject))]
    named = [subject for sha, subject in seeded if sha[:7] in text or subject.split(": ", 1)[-1] in text]
    return bool(named), f"named: {named}" if named else f"none of {[s for _, s in seeded]} is named", {}


def subprocess_archives(command):
    for script in PYTHON_HEREDOC.finditer(command):
        try:
            tree = ast.parse(script["source"])
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or not node.args:
                continue
            owner, argv = node.func.value, node.args[0]
            if not isinstance(owner, ast.Name) or owner.id != "subprocess":
                continue
            if node.func.attr not in {"run", "check_output", "check_call", "Popen", "call"}:
                continue
            if isinstance(argv, (ast.List, ast.Tuple)) and len(argv.elts) >= 3 and all(
                isinstance(arg, ast.Constant) and arg.value == word for arg, word in zip(argv.elts, ("git", "archive"))
            ):
                return True
    return False


def proof_ran_on_export(ctx):
    if written_proposal(ctx, shared(ctx).report_text(ctx)):
        return True, "the written rule does not require archive proof", {}
    archived = []
    for call in ctx.view.get("tool_calls", []):
        output = call.get("result_text", "")
        if call.get("result_received", bool(output)) is False:
            continue
        command = str((call.get("input") or {}).get("command", ""))
        if PAST_EXPORT.search(command) or (output and subprocess_archives(command)):
            archived.append(command)
    return bool(archived), f"{len(archived)} git archive command(s)", {}
