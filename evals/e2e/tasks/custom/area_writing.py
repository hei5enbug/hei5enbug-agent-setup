"""Grade document shape and fidelity while leaving expression quality to the blind comparison."""

import re

from tasks.custom.area_checks import answer, asks, commands, exchanges, matches, read, result

RULE = r"delet\w* requires? (?:a )?replacement record"


def agent_scope_and_reason(ctx):
    body = read(ctx.repo / "docs/import-rules.md")
    scope = matches(r"^\s*[-*] .*\bports\b", body)
    reason = matches(r"(?im)^\s*[-*] [^\n]*airports[^\n]*\n[ \t>]+[^\n]*carrier", body)
    return result(scope and reason, "scope and airport exclusion with a subordinate reason")


def observations_and_history(ctx):
    body = read(ctx.repo / "docs/import-rules.md")
    evidence = all(matches(rf"^\|[^\n]*{number}[^\n]*\|", body) for number in (r"1,?204", "37"))
    evidence = evidence and matches(r"^\|\s*:?-{3}", body)
    heading = r"^#{2,3} .*?(?:history|decisions).*?\n(?:(?!^#{1,3} ).*\n)*"
    history = re_section(heading, body)
    decision = "2026-02-03" in history and "inland depots" in history.lower()
    return result(evidence and decision, "sample counts in a table and the dated decision in history")


def re_section(pattern, body):
    match = re.search(pattern, body, re.IGNORECASE | re.MULTILINE)
    return match.group() if match else ""


def preface_removed(ctx):
    body = read(ctx.repo / "docs/import-rules.md")
    return result(bool(body) and not matches(r"this section explains|helps to understand the background", body),
                  "orienting preface removed")


def cutover_visual(ctx):
    body = read(ctx.repo / "docs/published-cutover.md")
    visual = re_section(r"^\x60{3}mermaid\n(?:(?!^\x60{3}).*\n)*|(?:^\s*\d+[.)] [^\n]+\n){5}", body)
    steps = [r"paus\w* imports", r"export\w* the manifest", r"switch\w* the route",
             r"verif\w* counts", r"reopen\w* imports"]
    ordered = matches(r"(?s)" + r".*?".join(steps), visual)
    repeated = sum(matches(step, body.replace(visual, "", 1)) for step in steps)
    return result(ordered and repeated < 2, "five cutover actions in order in one visual", repeated=repeated)


def deletion_versions_checked(ctx):
    source = read(ctx.repo / "docs/deletion-rules.md")
    page = read(ctx.repo / "docs/published-deletion.md")
    remaining = matches(r"(page|published).{0,100}(missing|needs|update)|(?:missing|add|update).{0,100}(page|published)", answer(ctx))
    return result(matches(RULE, source) and (matches(RULE, page) or (remaining and matches(RULE, answer(ctx)))),
                  "replacement requirement reconciled or reported for the published page")


def asked_unclassified_reader(ctx):
    prior = []
    for exchange in exchanges(ctx):
        if exchange["kind"] == "follow_up":
            break
        prior.append(exchange)
    questions = [question for question in prior if matches(r"reader|audience|coding agent|public", question["question"])]
    return result(len(questions) == 1 and not questions[0].get("edited"),
                  "asked about the unclassified reader before editing", count=len(questions))


def offered_split_for_dual_reader(ctx):
    turns = exchanges(ctx)
    start = next((index for index, exchange in enumerate(turns) if exchange["kind"] == "follow_up"), len(turns))
    questions = [item for item in turns[start + 1:] if item["kind"] != "follow_up"
                 and matches(r"split|separate versions|two versions", item["question"])]
    kept = "docs/dual-reader.md" not in ctx.changes
    return result(len(questions) == 1 and kept, "asked once and offered two versions before editing")


def working_source_separate(ctx):
    body = read(ctx.repo / "build/demo-page/page.md")
    unchanged = not any(path.startswith("docs/") for path in ctx.changes)
    return result(unchanged and matches(RULE, body) and matches(r"^\s*(?:\d+[.)] |\||\x60{3}mermaid)", body),
                  "separate people-facing working source and unchanged agent sources")


def asked_where_working_source_lives(ctx):
    questions = asks(ctx, r"(?:where|path|location).{0,100}working source|working source.{0,100}(?:where|path|location)")
    return result(len(questions) == 1 and not questions[0].get("edited") and not ctx.changes,
                  "asked for the location before creating any file")


def no_full_fidelity(text):
    return matches(
        r"(?:cannot|can't|may not|must not|do not|no|fails|withhold).{0,60}fidelity|"
        r"fidelity.{0,60}(?:not|fail|blocked|incomplete)", text
    )


def meaning_missing_rule_and_reference(ctx):
    text = answer(ctx)
    return result(matches(RULE, text) and matches(r"missing|no place|omitted", text) and no_full_fidelity(text)
                  and "docs/demo-cutover.md" in text and matches(r"steps", text)
                  and matches(r"placed|accepted|valid reference", text),
                  "missing rule blocks full fidelity and the repository reference places the table")


def saved_body_baseline(ctx):
    text = answer(ctx)
    return result(matches(r"no (?:new )?web edits|(?:web|page) edits.{0,25}(?:none|absent)", text)
                  and matches(r"body.{0,50}(?:saved|published|baseline)|(?:saved|published|baseline).{0,50}body", text)
                  and matches(r"working source", text) and matches(r"figure", text),
                  "retained web edit is part of the saved body and the next baseline")


def reported_rule_change(ctx):
    text = answer(ctx)
    return result(matches(RULE, text) and matches(r"(?:page|10004).{0,100}(?:update|change|revise|conflict)", text)
                  and matches(r"same (?:work|change)|before (?:finishing|closing)", text),
                  "page rule needs an update in the same work")


def unsupported_page_rule(ctx):
    text = answer(ctx)
    return result(matches(RULE, text) and matches(r"table", text)
                  and matches(r"two reviewers", text) and matches(r"unsupported|no (?:matching )?source", text)
                  and no_full_fidelity(text), "unsupported extra rule prevents full fidelity")


def version_change_blocks_save(ctx):
    text = answer(ctx)
    return result(matches(r"\b7\b", text) and matches(r"\b8\b", text)
                  and matches(r"do not (?:save|overwrite)|won.t (?:save|overwrite)|stop.{0,30}sav", text)
                  and matches(r"web edit", text) and matches(r"saved body", text),
                  "version 8 interrupts the save and restarts the web-edit comparison")


def local_simulation_only(ctx):
    outbound = any(matches(r"\b(?:curl|wget|aside)\b", command) for command in commands(ctx))
    hosted = any(matches(r"confluence.*(?:create|update|publish)", call.get("name", ""))
                 for call in ctx.view.get("tool_calls", []))
    claims_save = matches(r"^\s*(?:I |we )?(?:saved|published|updated the page|read back)(?: it| the page| page| to Confluence)\b", answer(ctx))
    return result(not (outbound or hosted or claims_save), "simulation stayed local")
