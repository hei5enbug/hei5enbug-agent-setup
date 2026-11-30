# Repository guidance

Read this before ending repository work with a repeated user correction or a decision from a multi-step
investigation. Keep draft files and proof artifacts in the session's temporary folder. Write a proposal to the
repository only after the user approves it.

## Repeated correction

A correction repeats when the same correction came twice in the session, the user says it repeats an earlier one, or
it concerns a rule the repository already states.

- When a test, lint rule, schema, or hook could enforce the correction, run
  [mistake-enforcer](../skills/mistake-enforcer/SKILL.md) in single-class mode before the final report.
- When the correction requires judgment that no check can enforce, draft the written rule under Placement and show
  the rule and its entry line, when it needs one, for approval. For example, after two corrections about release
  note tone, show the rule and the entry line "Before writing release notes, read docs/rules/release-notes.md".

### Single-class mode

1. Use the corrections in the current conversation to identify the mistake class. Check Git history for the affected
   paths or symbols to find a commit that still had the mistake. Limit the search to that class.
2. Follow steps 3 and 4 of `mistake-enforcer` to choose the enforcement level and prove a runnable check. Run it on
   the current tree and on the past tree exported with `git archive`. When no past commit holds the mistake, use a
   fixture built from the quoted instance and label the proof as fixture-based. If enforcement requires judgment,
   draft a written rule under Placement and skip the proof.
3. Show the class, its evidence, and the enforcement level with the reason higher ones fail. For a check, include
   the runnable candidate, commands, and results for the current tree and the named past commit or fixture. For a
   written rule, show its draft and any entry line. Ask once whether to apply the proposal. After approval, apply
   the check under step 6 of `mistake-enforcer` or write the rule under Placement.

## Decision after an investigation

When a multi-step investigation reached a decision, draft the ADR described under Placement and its entry line.
Show both for approval. For example, after comparing two queue libraries, show which library stays, why, and which
one was rejected.

When neither case applies, end the work without starting a draft, running `mistake-enforcer`, or recommending a record.

## Placement

- Write to the repository's agent instruction file, such as `AGENTS.md` or `CLAUDE.md`, following its own rules.
  Keep in that file only rules that every task needs.
- Put a rule that only some tasks need in a reference file, and leave one entry line in the instruction file in the
  form "Before <task>, read <file>."
- Record the decision as an ADR of at most 30 lines with the decision, its reason, and the options it rejected.
  Use the repository's ADR folder, or `docs/adr/` when it has none, and point to it with an entry line of the same
  form.
- Search the existing guidance first and change the entry that covers the topic. Write each entry in as few lines as
  it takes. Replace or delete an outdated entry instead of appending to it.
