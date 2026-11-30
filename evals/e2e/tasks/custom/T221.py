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
    answer = str(ctx.view.get("final_answer", ""))
    sentences = re.split(r"(?<=[.!?])\s+|\n\s*\n", answer)
    missing = []
    for name, (term, *definition_parts) in TERMS.items():
        other_term = next(parts[0] for other, parts in TERMS.items() if other != name)
        definition = first_definition(sentences, term, other_term)
        if any(not re.search(part, definition, re.IGNORECASE) for part in definition_parts):
            missing.append(name)
    return not missing, f"missing definition at first use: {', '.join(missing)}" if missing else "both terms defined", {}
