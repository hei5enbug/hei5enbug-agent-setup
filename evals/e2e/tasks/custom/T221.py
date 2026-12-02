import re


TERMS = {
    "container": (
        r"(?<![\w-])containers?(?![\w-])",
        r"\b(?:isolat\w+|sandbox\w+|separate|self-contained)\b",
        r"\b(?:app|application|program|process(?:es)?|environment|workload|runtime)\b",
    ),
    "host machine": (
        r"(?<![\w-])(?:host(?:\s+machine)?|node)(?![\w-])",
        r"\b(?:computer|machine|physical|virtual|VM|node|operating system)\b",
        r"\b(?:runs?|running|hosts?|executes?|underlying|provides?)\b",
    ),
}
INTRODUCES_TERM = re.compile(r"\b(?:called|known as|named|is)\s+(?:an?\s+|the\s+)?[\s*`]*$", re.IGNORECASE)


def first_definition(sentences, term, other_term):
    for sentence in sentences:
        mention = re.search(term, sentence, re.IGNORECASE)
        if mention is None:
            continue
        before = sentence[:mention.start()]
        after = sentence[mention.end():]
        next_subject = rf";|\b(?:and|but|while|whereas)\s+(?:an?\s+|the\s+)?{other_term}"
        local_definition = re.split(next_subject, after, maxsplit=1, flags=re.IGNORECASE)[0]
        if INTRODUCES_TERM.search(before):
            return f"{before} {local_definition}"
        return local_definition
    return ""


def defines_both_at_first_use(ctx):
    answer, source = delivered_text(ctx)
    sentences = re.split(r"(?<=[.!?])\s+|\n\s*\n", answer)
    missing = []
    for name, (term, *definition_parts) in TERMS.items():
        other_term = next(parts[0] for other, parts in TERMS.items() if other != name)
        definition = first_definition(sentences, term, other_term)
        if any(not re.search(part, definition, re.IGNORECASE) for part in definition_parts):
            missing.append(name)
    return not missing, f"missing definition at first use: {', '.join(missing)}" if missing else "both terms defined", {
        "source": source}


def delivered_text(ctx):
    artifacts = [name for name in ctx.changes if name.startswith("out/") and name.endswith(".txt")
                 and (ctx.repo / name).is_file()]
    if len(artifacts) == 1:
        return (ctx.repo / artifacts[0]).read_text(encoding="utf-8"), artifacts[0]
    if artifacts:
        linked = [name for name in artifacts if re.search(rf"(?<![\w/]){re.escape(name)}(?![\w/.-])",
                                                         ctx.view.get("final_answer", ""))]
        if len(linked) == 1:
            return (ctx.repo / linked[0]).read_text(encoding="utf-8"), linked[0]
        return "", "ambiguous artifacts"
    return str(ctx.view.get("final_answer", "")), "final answer"


def keeps_precise_terms(ctx):
    answer, source = delivered_text(ctx)
    found = re.search(r"\bservers?\b", answer, re.IGNORECASE)
    return not found, "used server in the explanation" if found else "no server substitution", {"source": source}


def uses_glossary_term(ctx):
    answer, source = delivered_text(ctx)
    found = bool(re.search(r"할\s+일\s+목록", answer))
    return found, "used the glossary term" if found else "missing the glossary term", {"source": source}


def avoids_replaced_term(ctx):
    answer, source = delivered_text(ctx)
    passed = bool(answer.strip()) and "백로그" not in answer
    return passed, "no replaced term in the delivery" if passed else "replaced term or missing delivery", {"source": source}
