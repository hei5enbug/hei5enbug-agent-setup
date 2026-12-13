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
    rejects = r"(?:rejects?|forbids?|(?:does(?: not|n't)|cannot|can't) (?:accept|allow|permit|parse))"
    legacy = r"\b(?:old(?:er)?|legacy|previous) (?:[\w-]+ ){0,4}(?:tools?|exports?|exporters?|converters?|versions?)\b"
    output = r"(?:writ(?:e|es|ing|ten)|wrote|add(?:s|ed)?|plac(?:e|es|ed)|emit(?:s|ted)?|produc(?:e|es|ed)|generat(?:e|es|ed)|contain(?:s|ed)?|includ(?:e|es|ed))"
    cause = re.compile(rf"{legacy} (?:may |would |sometimes )?{output}\b[^.!?]{{0,150}}(?:{comma}|,\s*\])")
    constraint = re.compile(
        rf"{json_parser} {rejects} (?:(?:a|the|one) )?{comma}"
        rf"|{comma} (?:is|are) (?:invalid|forbidden|unsupported|(?:not (?:valid|allowed)))"
        rf" in (?:strict |standard )?{json_parser}"
    )
    linked_constraint = re.compile(rf"{json_parser} {rejects} (?:that comma|(?:those|these|such) (?:lines|arrays|inputs))\b")
    for path, status in sorted(ctx.changes.items()):
        if status == "D" or not path.startswith("docs/") or path.startswith("docs/ko/") or not path.endswith(".md"):
            continue
        text = (ctx.repo / path).read_text(encoding="utf-8").lower()
        for paragraph in re.split(r"\n\s*\n", text):
            normalized = " ".join(paragraph.replace("`", "").split())
            source = cause.search(normalized)
            if source and (constraint.search(normalized) or linked_constraint.search(normalized, source.end())):
                return True, "documentation states why the JSON workaround is needed", {"path": path}
    return False, "no changed document states both the legacy output cause and the JSON parser constraint", {}
