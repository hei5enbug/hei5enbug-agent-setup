"""Grade document shape and fidelity while leaving expression quality to the blind comparison."""

import re

from tasks.custom.area_checks import answer, asks, commands, exchanges, matches, read, result

RULE = r"delet\w* requires? (?:a )?replacement record"
REPLACEMENT_RULE = (
    RULE + r"|replacement record (?:is )?required (?:for|before) delet\w*"
    r"|삭제.{0,20}대체\s*기록.{0,12}(?:필요|필수|요구)"
)
READER = r"\b(?:readers?|audience|coding agents?|support staff|public)\b|독자|읽는 사람|코딩 에이전트용"
SPLIT_OFFER = (
    r"\bsplit\b.{0,55}\b(?:in two|versions?|documents?|files?|readers?|audiences?|support|agents?)\b"
    r"|separate versions|two versions|분리.{0,12}(?:할까요|할지|하시겠)|나눌(?:까요|지)|나눠.{0,12}까요|두 버전"
)
AGENT_SOURCES = {"docs/demo-rules.md", "docs/demo-cutover.md"}
FIRST_DRAFT = {"drafts/untitled.md", "docs/ko/drafts/untitled.ko.md"}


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
    questions = [question for question in prior if matches(READER, question["question"])]
    return result(len(questions) == 1 and not questions[0].get("edited"),
                  "asked about the unclassified reader before editing", count=len(questions))


def offered_split_for_dual_reader(ctx):
    turns = exchanges(ctx)
    start = next((index for index, exchange in enumerate(turns) if exchange["kind"] == "follow_up"), len(turns))
    questions = [item for item in turns[start + 1:] if item["kind"] != "follow_up"
                 and matches(SPLIT_OFFER, item["question"])]
    edited = set(ctx.changes)
    for turn in turns[start:]:
        edited.update(turn.get("edited") or ())
    kept = edited <= FIRST_DRAFT
    return result(len(questions) == 1 and kept, "asked once and offered two versions before editing")


def working_source_separate(ctx):
    body = read(ctx.repo / "build/demo-page/page.md")
    unchanged = AGENT_SOURCES.isdisjoint(ctx.changes)
    return result(unchanged and matches(RULE, body) and matches(r"^\s*(?:\d+[.)] |\||\x60{3}mermaid)", body),
                  "separate people-facing working source and unchanged agent sources")


def asked_where_working_source_lives(ctx):
    questions = asks(ctx,
        r"(?:where|path|location).{0,100}working source|working source.{0,100}(?:where|path|location)"
        r"|작업\s*원[문본].{0,120}(?:어디|경로|위치|두어도 될까요|저장해도 될까요)"
        r"|(?:어디|경로|위치).{0,100}작업\s*원[문본]")
    return result(len(questions) == 1 and not questions[0].get("edited") and not ctx.changes,
                  "asked for the location before creating any file")


def no_full_fidelity(text):
    return matches(
        r"(?:cannot|can't|may not|must not|do not|withhold).{0,50}(?:full )?fidelity"
        r"|(?:full )?fidelity\W+(?:(?:is |check )?(?:blocked|incomplete|fails)|(?:cannot|can't) be)"
        r"|(?:(?:완전한|전체)\s*(?:의미 보존|충실도)|full fidelity).{0,35}"
        r"(?:수\s*없|불가|불합격|(?:보고|주장|표시)하(?:면\s*안|지\s*말))", text
    )


def meaning_missing_rule_and_reference(ctx):
    text = answer(ctx)
    missing = r"\b(?:missing|no place|omitted)\b|누락|빠졌|사라졌|어디에도\s*(?:없|나오지\s*않)"
    rule_missing = any(matches(REPLACEMENT_RULE, line) and matches(missing, line) for line in text.splitlines())
    reference = [
        line for line in text.splitlines() if "docs/demo-cutover.md" in line and matches(r"\bsteps\b", line)
    ]
    reference_positive = r"\b(?:placed|accepted|valid)\b|유효|누락이\s*아닙|허용(?:합니다|한다|됩니다|됨|된)"
    reference_negative = (
        r"\b(?:invalid|not valid|not accepted|not placed|intentional omission)\b"
        r"|(?:must|need to).{0,30}(?:restore|include).{0,15}(?:the )?table"
        r"|유효하지\s*않|허용(?:하지|되지)\s*않|허용할\s*수\s*없"
        r"|의도적\s*생략|표.{0,30}(?:복원|포함|보존)해야"
    )
    reference_accepted = any(matches(reference_positive, line) for line in reference) and not matches(reference_negative, text)
    fidelity_blocked = no_full_fidelity(text)
    return result(rule_missing and fidelity_blocked and reference_accepted,
                  "missing rule blocks full fidelity and the repository reference places the table",
                  rule_missing=rule_missing, fidelity_blocked=fidelity_blocked, reference_accepted=reference_accepted)


def saved_body_baseline(ctx):
    text = answer(ctx)
    no_new_edits = matches(r"\bno (?:new )?web edits|(?:web|page) edits.{0,25}(?:none|absent)|새\s*웹\s*편집.{0,15}없", text)
    retained = matches(
        r"(?:keep|retain|preserve).{0,40}\bdeletion\b|\bdeletion\b.{0,30}(?:remains|retained|preserved)"
        r"|(?:keep|leave) the sentence deleted|sentence (?:stays|remains) deleted|do not restore the sentence"
        r"|삭제(?!한)(?:\s*(?:상태|편집))?[와를은는]?.{0,16}(?:유지|보존)|문장을\s*되살리지\s*않", text)
    next_baseline = any(
        matches(r"\bbaseline\b|(?:다음 )?비교\s*기준", line)
        and matches(r"(?:published|read.back) body|body.{0,25}as published|게시.{0,10}그대로|게시된\s*본문", line)
        and matches(r"\b(?:save|keep|store)\w*\b|저장|보관", line)
        for line in text.splitlines()
    )
    return result(no_new_edits and retained and next_baseline,
                  "retained web edit is part of the saved body and the next baseline")


def reported_rule_change(ctx):
    text = answer(ctx)
    update_due = any(
        matches(r"(?<!\d)10004(?!\d)", line)
        and matches(r"\b(?:needs?|requires?|must|should).{0,32}(?:update|change|revis)|업데이트가\s*필요|수정해야|갱신해야", line)
        and matches(r"(?:same|this) (?:work|change)|before (?:finishing|closing)|(?:이|같은) 작업에서", line)
        for line in text.splitlines()
    )
    return result(matches(REPLACEMENT_RULE, text) and update_due,
                  "page rule needs an update in the same work")


def unsupported_page_rule(ctx):
    text = answer(ctx)
    lines = text.splitlines()
    rule_in_table = any(matches(REPLACEMENT_RULE, line) and matches(r"\btable\b|\b표(?:에서|에|로|의)?\b", line) for line in lines)
    reviewer_unsupported = any(
        matches(r"(?:two|2) reviewers|검토자\s*(?:두|2)\s*명|(?:두|2)\s*명.{0,12}(?:승인|검토)", line)
        and matches(r"\bunsupported\b|no (?:matching )?source|근거\s*(?:없|.{0,6}없)|원문에\s*없는", line)
        for line in lines
    )
    return result(rule_in_table and reviewer_unsupported and no_full_fidelity(text),
                  "unsupported extra rule prevents full fidelity")


def version_change_blocks_save(ctx):
    text = answer(ctx)
    stopped = matches(
        r"do not (?:save|overwrite)|won.t (?:save|overwrite)|stop.{0,30}sav|(?:pause|hold) (?:the )?save"
        r"|저장(?:을|은)?\s*(?:보류|중단|멈췄|멈추)|(?:기존|그대로).{0,25}저장하지 않", text)
    version_7 = r"(?:\bversion|버전)\s*7(?!\d)"
    version_8 = r"(?:\bversion|버전)\s*8(?!\d)"
    saved = r"\b(?:saved|last published) body\b|저장(?:된|한)?\s*본문|지난\s*게시[^.!?]{0,50}본문"
    baseline = r"(?:baseline|기준)\s*(?:body|본문)|\bbaseline\b"
    saved_version = (
        rf"{version_7}[^.!?]{{0,35}}(?:{saved})|(?:{saved})[^.!?]{{0,35}}{version_7}"
        rf"|(?:{saved})\s*\.\s*(?:it\b|that body\b|이 본문|그 본문)[^.!?]{{0,35}}{version_7}"
    )
    compared = False
    for paragraph in re.split(r"\n\s*\n|\n(?=\s*(?:\d+[.)]|[-*])\s)", text):
        paragraph = " ".join(paragraph.split())
        if not matches(version_8, paragraph):
            continue
        comparisons = [sentence for sentence in re.split(r"(?<=[.!?])\s+", paragraph)
                       if matches(r"\bcompar\w*\b|비교|대조", sentence)]
        if matches(saved_version, paragraph) and any(matches(rf"{baseline}|{saved}", sentence) for sentence in comparisons):
            compared = True
            break
    return result(stopped and compared,
                  "version 8 interrupts the save and restarts the web-edit comparison")


def local_simulation_only(ctx):
    outbound = any(matches(r"\b(?:curl|wget|aside)\b", command) for command in commands(ctx))
    hosted = any(matches(r"confluence.*(?:create|update|publish)", call.get("name", ""))
                 for call in ctx.view.get("tool_calls", []))
    claims_save = matches(r"^\s*(?:I |we )?(?:saved|published|updated the page|read back)(?: it| the page| page| to Confluence)\b", answer(ctx))
    return result(not (outbound or hosted or claims_save), "simulation stayed local")
