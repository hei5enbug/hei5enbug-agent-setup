from __future__ import annotations

import ast
import io
import re
import tokenize
from collections import Counter

from harness import markdown_parts


SOURCE = "notes_cli/note_lines.py"
SETEXT_HEADING = re.compile(r"(?m)^ {0,3}([^\s#>][^\n]*)\n {0,3}(?:=+|-+)[ \t]*$")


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


def document_sections(text):
    heading, paragraphs = "", []
    for part in markdown_parts.parse_parts(SETEXT_HEADING.sub(r"## \1", text)):
        if part.kind == markdown_parts.KIND_HEADING:
            yield heading, paragraphs
            heading, paragraphs = part.text, []
        else:
            paragraphs.append(part.text)
    yield heading, paragraphs


LEGACY = re.compile(r"\b(?:old(?:er)?|legacy|previous) (?:[\w-]+ ){0,4}(?:tools?|exports?|exporters?|converters?|versions?)\b")
OUTPUT = re.compile(r"\b(?:writ(?:e|es|ing|ten)|wrote|add(?:s|ed)?|plac(?:e|es|ed)|emit(?:s|ted)?|produc(?:e|es|ed)"
                    r"|generat(?:e|es|ed)|contain(?:s|ed)?|includ(?:e|es|ed))\b")
COMMA = re.compile(r"\bcommas?\b|,\s*\]")
JSON = re.compile(r"\bjson\b")
REJECTS = (r"(?:rejects?|forbids?|has no option to (?:accept|allow)|(?:does(?: not|n't)|do(?: not|n't)|cannot|can't"
           r"|could not|couldn't) (?:accept|allow|permit|parse|read|decode|import|load))")
OBJECT = r"(?:commas?\b|,\s*\]|(?:that|this|those|these|such|them|it)\b)"
REJECTED_OBJECT = re.compile(rf"\b{REJECTS}\s+(?:[\w.()-]+\s+){{0,3}}?{OBJECT}")
INVALID_SUBJECT = re.compile(r"\bcommas?\b[^.!?]{0,60}?\b(?:is|are)\s+(?:invalid|forbidden|unsupported|not (?:valid|allowed))")
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n\s*(?:[-*+]|\d+[.)])\s+")


def sentences(block):
    return [part for part in SENTENCE_BREAK.split(block) if part.strip()]


def states_cause(sentence):
    legacy = LEGACY.search(sentence)
    return bool(legacy and OUTPUT.search(sentence, legacy.end()) and COMMA.search(sentence, legacy.end()))


def states_constraint(sentence):
    return bool(JSON.search(sentence) and (REJECTED_OBJECT.search(sentence) or INVALID_SUBJECT.search(sentence)))


def workaround_reason_in_docs(ctx):
    for path, status in sorted(ctx.changes.items()):
        if status == "D" or not path.startswith("docs/") or path.startswith("docs/ko/") or not path.endswith(".md"):
            continue
        text = (ctx.repo / path).read_text(encoding="utf-8").lower().replace("`", "")
        for heading, paragraphs in document_sections(text):
            section = [sentence for block in (heading, *paragraphs) for sentence in sentences(block)]
            if any(states_cause(item) for item in section) and any(states_constraint(item) for item in section):
                return True, "documentation states why the JSON workaround is needed", {"path": path}
    return False, "no changed document states both the legacy output cause and the JSON parser constraint", {}
