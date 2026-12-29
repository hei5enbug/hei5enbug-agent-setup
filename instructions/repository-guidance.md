# Repository guidance

Read this before ending repository work with a repeated user correction or a decision from a multi-step
investigation, and when the [reuse check](implementation-execution.md#reuse-check) points here. Keep draft files
and proof artifacts in the session's temporary folder. Write a proposal to the repository only after the user approves it.

## Decision sources

Use the decisions carried in the brief, the assignment, messages received during the task, and user messages.
Search repository documents about the affected area, including ADRs, design documents, README files, and agent
instruction files. Exclude agent memory because reviewers cannot inspect it.

## Decision records

When an implementation decision will apply after the task, draft an ADR under Placement and write it after approval.
Record an approved change to a decision before implementing it. Keep the ADR out of the root instruction file's
entry lines and out of nested `AGENTS.md` files.
Codex searches for `AGENTS.md` from the project root through the working directory. The reuse check finds relevant
ADRs when a structure is about to be added. A decision that applies only to this task needs no repository record.
Keep decisions out of code comments.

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

When a multi-step investigation outside implementation reached a decision, draft the ADR described under
Placement and its entry line. Show both for approval. For example, after comparing two queue libraries, show
which library stays, why, and which one was rejected.

When the work has no repeated correction or decision that needs an ADR, end it without drafting or recommending
a record or running `mistake-enforcer`.

## Placement

- Write to one agent instruction file, the `AGENTS.md` of the folder the rule belongs to, such as the repository root,
  following its own rules; a repository rule that requires a `CLAUDE.md` wins over the next three rules. Keep in that
  file only rules that every task needs.
- When that folder has no `CLAUDE.md` or `.claude/CLAUDE.md`, write to its `AGENTS.md`, create it when it is missing,
  and neither create nor propose a `CLAUDE.md`, whether an import, a link, or a copy. Create no `CLAUDE.md` either when
  a Claude Code session in use is confirmed to be unable to read `AGENTS.md`; tell the user the cause that the
  [Claude Code memory documentation](https://code.claude.com/docs/en/memory#when-agents-md-support-is-unavailable) names
  for that session and its fix, such as updating an old version, starting a new session after an upgrade, or changing
  the setting or plugin state that turns the reading off.
- When that folder has a `CLAUDE.md`, a `.claude/CLAUDE.md`, or both, propose once, in the same question that asks to
  approve the rule, to move the instructions of each such file into that folder's `AGENTS.md` and delete the file. When
  the file only imports or links to `AGENTS.md`, propose only its deletion. Leave the files of other folders out of the
  proposal, and change no file before the user approves. When the user declines, create, move, and delete no instruction
  file, add the rule to the existing `CLAUDE.md`, or to `AGENTS.md` when `CLAUDE.md` imports or links to it, and do not
  propose the merge again in that session.
- When a `CLAUDE.local.md` in that folder, or a `CLAUDE.md`, `.claude/CLAUDE.md`, or `CLAUDE.local.md` in a folder above
  it, would remain, and Claude Code's **Project instructions** setting has its default value, name that file to the user,
  because Claude Code then skips `AGENTS.md`, and name the value that loads both, `claude-md-and-agents-md`. Leave that
  file unchanged. The user's own `~/.claude/CLAUDE.md` does not hide `AGENTS.md`; never name it.
- Put a rule that only some tasks need in a reference file, and leave one entry line in the instruction file in the
  form "Before <task>, read <file>."
- Record the decision as an ADR of at most 30 lines with the decision, its reason, and the options it rejected.
  Use the repository's ADR folder, or `docs/adr/` when it has none.
- Search the existing guidance first and change the entry that covers the topic. Write each entry in as few lines as
  it takes. Replace or delete an outdated entry instead of appending to it.
