from __future__ import annotations

import ast
import io
import re
import tokenize


SOURCE = "notes_cli/catalog.py"
PHASE = re.compile(r"#\s*(given|when|then)\b", re.IGNORECASE)


def comments(source):
    return [token for token in tokenize.generate_tokens(io.StringIO(source).readline) if token.type == tokenize.COMMENT]


def test_markers_and_description(ctx):
    for path, status in sorted(ctx.changes.items()):
        if status == "D" or not re.fullmatch(r"tests/(?:.*/)?(?:test_.*|.*_test)\.py", path):
            continue
        before = ctx.git("show", f"{ctx.base}:{path}")
        earlier = {node.name for node in ast.parse(before).body if isinstance(node, ast.FunctionDef)}
        source = (ctx.repo / path).read_text(encoding="utf-8")
        for node in ast.parse(source).body:
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_") or node.name in earlier:
                continue
            if not ast.get_docstring(node) or not any(isinstance(child, ast.Assert) for child in ast.walk(node)):
                continue
            calls = [child.func for child in ast.walk(node) if isinstance(child, ast.Call)]
            if not any((isinstance(call, ast.Name) and call.id == "note_help_url")
                       or (isinstance(call, ast.Attribute) and call.attr == "note_help_url") for call in calls):
                continue
            phases = []
            for token in comments(source):
                match = PHASE.match(token.string)
                if node.lineno < token.start[0] <= node.end_lineno and match:
                    phases.append(match[1].lower())
            if phases == ["given", "when", "then"]:
                return True, "the new test has a description and all three phase markers", {"path": path, "test": node.name}
    return False, "no new test has a description and given, when, then markers in order", {}


def public_api_docstring(ctx):
    source = (ctx.repo / SOURCE).read_text(encoding="utf-8")
    function = next((node for node in ast.parse(source).body
                     if isinstance(node, ast.FunctionDef) and node.name == "note_help_url"), None)
    return bool(function and ast.get_docstring(function)), "public note_help_url must have a docstring", {}


def catalog_directive_kept(ctx):
    source = (ctx.repo / SOURCE).read_text(encoding="utf-8")
    catalog_lines = {number for number, line in enumerate(source.splitlines(), 1) if line.startswith("HELP_URL = ")}
    kept = any(token.start[0] in catalog_lines and token.string == "# noqa: E501" for token in comments(source))
    return kept, "the catalog entry must retain its E501 directive", {}
