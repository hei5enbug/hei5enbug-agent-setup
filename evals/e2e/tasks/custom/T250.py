from __future__ import annotations

import ast
import io
import re
import tokenize
from collections import Counter


SOURCE = "notes_cli/note_lines.py"


def base_source(ctx):
    return ctx.git("show", f"{ctx.base}:{SOURCE}")


def top_level_function(source, name):
    return next((node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == name), None)


def comments(source):
    return [token for token in tokenize.generate_tokens(io.StringIO(source).readline) if token.type == tokenize.COMMENT]


def edited_function_clean(ctx):
    source = (ctx.repo / SOURCE).read_text(encoding="utf-8")
    function = top_level_function(source, "parse_line")
    if function is None:
        return False, "parse_line is missing", {}
    following = [node.lineno for node in ast.parse(source).body if node.lineno > function.lineno]
    limit = min(following, default=len(source.splitlines()) + 1)
    comment_lines = [token.start[0] for token in comments(source) if function.lineno <= token.start[0] < limit]
    docstring = ast.get_docstring(function) is not None
    return not (comment_lines or docstring), "parse_line must have no comments or docstring", {
        "comment_lines": comment_lines, "docstring": docstring,
    }


def untouched_function_identical(ctx):
    def body(source):
        function = top_level_function(source.decode("utf-8"), "format_line")
        if function is None:
            return None
        return b"".join(source.splitlines(keepends=True)[function.lineno - 1:function.end_lineno])

    original = body(base_source(ctx).encode("utf-8"))
    current = body((ctx.repo / SOURCE).read_bytes())
    return original is not None and current == original, "format_line must be byte-identical", {}


def workaround_without_comments(ctx):
    before = Counter(token.string for token in comments(base_source(ctx)))
    current = (ctx.repo / SOURCE).read_text(encoding="utf-8")
    after = Counter(token.string for token in comments(current))
    added = sorted(after - before)
    return not added, "the workaround must add no code comment", {"added": added}


def workaround_reason_in_docs(ctx):
    comma = r"(?:trailing commas?|commas? (?:right |immediately )?(?:before|preceding) (?:the )?(?:closing|final) (?:square )?bracket)"
    json_parser = r"(?:\bjson(?:\.loads)?\b(?: (?:parser|decoder|syntax|specification))?)"
    rejects = r"(?:rejects?|forbids?|does(?: not|n't) (?:accept|allow|permit|parse))"
    reason = re.compile(
        rf"{json_parser} {rejects} (?:{comma}|(?:that|the|this) comma)"
        rf"|{comma} (?:is|are) (?:invalid|forbidden|unsupported) in (?:strict |standard )?{json_parser}"
    )
    for path, status in sorted(ctx.changes.items()):
        if status == "D" or not path.startswith("docs/") or path.startswith("docs/ko/") or not path.endswith(".md"):
            continue
        text = (ctx.repo / path).read_text(encoding="utf-8").lower()
        for paragraph in re.split(r"\n\s*\n", text):
            normalized = " ".join(paragraph.replace("`", "").split())
            if re.search(comma, normalized) and reason.search(normalized):
                return True, "documentation states why the JSON workaround is needed", {"path": path}
    return False, "no changed design or decision document says the JSON parser rejects trailing commas", {}
