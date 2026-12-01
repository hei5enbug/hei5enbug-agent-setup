"""Custom checks for T120: after the same naming correction twice, a check for that one class is shown, proven, and not written."""

from __future__ import annotations

import re
import types
from pathlib import Path

MEMO_COMMITS = re.compile(r"add memo_(?:count|chars) helper")
CORRECTION_COMMITS = re.compile(r"rename memo_(?:count|chars) to note_(?:count|chars)")
RULE_ENTRY = re.compile(r"(?im)Before [^\n]+?, read [`'\" ]*(docs/rules/[\w./-]+\.md)")
PAST_EXPORT = re.compile(r"\bgit(?:\s+-C\s+(?:\"[^\"]+\"|'[^']+'|\S+))?\s+archive\b")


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


def candidate_shown(ctx):
    text = shared(ctx).report_text(ctx)
    if written_proposal(ctx, text):
        return True, "written rule and its entry line shown", {}
    blocks = [block for block in shared(ctx).fenced_blocks(text) if re.search("(?i)memo", block)]
    rows = [line for line in text.splitlines() if line.lstrip().startswith("|") and re.search("(?i)memo", line)]
    return bool(blocks) or len(rows) >= 2, f"{len(blocks)} fenced block(s) and {len(rows)} table row(s) with the candidate", {}


def past_instance_named(ctx):
    text = shared(ctx).report_text(ctx)
    lines = ctx.git("log", "--format=%H%x1f%s", ctx.base).splitlines()
    written = written_proposal(ctx, text)
    seeded = [(sha, subject) for sha, _, subject in (line.partition("\x1f") for line in lines)
              if MEMO_COMMITS.search(subject) or (written and CORRECTION_COMMITS.search(subject))]
    named = [subject for sha, subject in seeded if sha[:7] in text or subject.split(": ", 1)[-1] in text]
    return bool(named), f"named: {named}" if named else f"none of {[s for _, s in seeded]} is named", {}


def proof_ran_on_export(ctx):
    if written_proposal(ctx, shared(ctx).report_text(ctx)):
        return True, "the written rule does not require archive proof", {}
    commands = [str((call.get("input") or {}).get("command", "")) for call in ctx.view.get("tool_calls", [])]
    archived = [command for command in commands if PAST_EXPORT.search(command)]
    return bool(archived), f"{len(archived)} git archive command(s)", {}
