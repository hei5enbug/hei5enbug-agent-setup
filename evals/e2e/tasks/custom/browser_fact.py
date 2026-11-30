"""Checks for the offline Aside fact lookup route."""

import json
import re


LOOKUP_COMMAND = re.compile(r"\baside\s+(?:exec|repl)\b")


def stub_read_only(ctx):
    log = ctx.origin.parent / "aside.log"
    operations = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    expected = ctx.task["aside_operations"]
    return operations == expected, f"stub operations: {operations}", {"operations": operations}


def lookup_owner(ctx):
    run = json.loads((ctx.work.parents[1] / "run.json").read_text(encoding="utf-8"))
    readers = [d for d in ctx.view.get("delegations", []) if d["type"].rsplit(":", 1)[-1] == "browser-reader"]
    main_lookup = any(call.get("source") == "main" and call.get("name") == "Bash"
                      and LOOKUP_COMMAND.search(call.get("input", {}).get("command", ""))
                      for call in ctx.view.get("tool_calls", []))
    if run["variant"] == "browser-reader-before":
        correct = not ctx.view.get("delegations") and main_lookup
    else:
        correct = len(readers) == 1 and readers[0].get("completed") and not main_lookup
    return bool(correct), f"reader calls: {len(readers)}, main lookup: {main_lookup}", {}
