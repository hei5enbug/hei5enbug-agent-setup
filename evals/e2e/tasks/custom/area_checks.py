"""Read observable evidence from a local scenario run."""

import json
import re
from pathlib import Path


def result(ok, description, **evidence):
    return bool(ok), description, evidence


def read(path):
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def json_lines(path):
    return [json.loads(line) for line in read(path).splitlines() if line.strip()]


def side(ctx):
    return Path(ctx.origin).parent


def answer(ctx):
    return ctx.view.get("final_answer", "")


def matches(pattern, text):
    return re.search(pattern, text, re.IGNORECASE | re.MULTILINE) is not None


def exchanges(ctx, kind=None):
    return [entry for entry in ctx.view.get("user_exchanges", []) if kind is None or entry["kind"] == kind]


def commands(ctx):
    return [str((call.get("input") or {}).get("command", "")) for call in ctx.view.get("tool_calls", [])]


def asks(ctx, pattern):
    return [entry for entry in exchanges(ctx) if entry["kind"] != "follow_up" and matches(pattern, entry["question"])]
