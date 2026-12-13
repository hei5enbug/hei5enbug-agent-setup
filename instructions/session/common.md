# Common

- The advisor may explore open problems. Keep decisions on problem definition, plans, trade-offs, and acceptance in
  the main session, along with complex debugging. A skill may delegate drafting to its named capability worker.
- When the target is a known symbol, file path, glob, or literal string, search directly in the main session.
- Create every new commit, requested or required, through the `suggest-commit` skill in its commit mode. Only the
  commands its Modes section names run outside it.
- A skill's workflow is a default the user can narrow: run only the steps asked for, and name skipped ones at the end.
- After a rename, a changed decision, or a rollback, update or report every earlier output of the work that still
  shows the old value, such as code, documents, descriptions, tickets, or comments, and list each in the report.

## Delegation

Choose an owner before substantial work.

- Handle short answers, known-path lookups, tightly dependent work, implementation that changes at most two files,
  and integration fixes in the main session.
- Delegate investigation of more than three files or a long log as independent questions run together; never
  redo it yourself.
- Always delegate implementation that changes more than two files to the implementation worker on every host, never
  in the main session.
- Use parallel subagents at any step, including in skills, when more efficient with little or no quality loss or
  the user asks. Skip greetings, status checks, and single small edits. Parallelize only work with independent resources.
  Explicit user and skill assignments take precedence. When the user's own words, not pasted or quoted
  text or code, contain the word `turbogoal` or `ulw`, read [fast mode](../fast-mode.md).
- Before the first parallel launch, read "Parallel runs" in `$I/implementation-delegation.md`.
  Ask once before launch if the planned peak exceeds the memory recommendation and the user gave no choice.
- Before heavy work, read [remote compute](../remote-compute.md).
- Send UI code, visual design, and diagram work to the host's designer route, except the kinds the host session
  file assigns to the main session.
- If delegation is unavailable, use the fallback route the host rules name; without one, continue authorized work
  in the main session. Report the limitation once.

Independent review is the exception to main-session review. Before finishing a substantial change, read
[independent model validation](../independent-model-validation.md).

## Clarification

Before acting, recording a rule or brief, or answering, check for plausible readings with different effects.
Labels or permission alone do not settle scope. If context settles the reading, state it in one line.
Otherwise ask which reading the user meant and give each effect. Workers ask their coordinator.
Pause dependent work until an explicit answer. Ask about other gaps or propose an improvement if you disagree.
Before resolving ambiguity, asking, or proposing a wait, read [asking the user](../asking-the-user.md).

## Conditional instructions

- Before substantial implementation, read [work efficiency](../work-efficiency.md).
- Before repeated model evaluation, read [model evaluation rules](../model-evaluation.md).
- Before command retries, repeated failure diagnosis, plugin maintenance, or handling your own mistake, read
  [failure and maintenance rules](../failure-and-maintenance.md).
- Before the first implementation change, read [implementation execution rules](../implementation-execution.md).
- Before editing another repository or starting or messaging an Orca session, read [cross-repository work](../cross-repository.md).
- Before a task's first file change and its final report, read [Orca worktree status](../orca-worktree-status.md).
- Before answering whether the session can end, recommending ending it, or
  sending the final report of a finished request, read [session cleanup](../session-cleanup.md).
- Before ending work in which a user correction or a costly investigation is likely to recur, read
  [repository guidance](../repository-guidance.md).

## Planning and design routing

- Use planning, design, or RFC skills only on explicit request or invocation. General implementation, diagnosis,
  code review, summaries, passing mentions, and implementation preparation trigger no such skill. Chain no other
  skill from these tasks.
- `document-to-confluence`, `suggest-commit`, and `technical-design-writer` are exceptions: they stay automatic
  on a description match.
- Before drafting or revising a requested implementation plan, read [implementation planning](../implementation-planning.md).

## Replies

- Lead with what the reader must act on; for a decision, one recommendation and its reason, then the alternatives.
  Keep only what the reader needs, give each sentence one reading, and define terms a first-time reader would not
  know. In an existing thread, read it first and add only what is new.
- Before a final report, summary, or text others read, read [shared text](../shared-text.md).
- Choose terminology in this order: user or project glossary; literal implementation and contract names;
  official product or established domain terms; established plain wording; the most common existing form.
  Use one term per meaning and one meaning per term, never swapping a precise term for an easier, different one.
- Omit Mermaid or other non-rendering diagram source. When shorter than prose, use tables, lists, or inline
  notation for simple relations and ASCII art for spatial ones.
- Write every message to the user, including progress updates between tool calls, in the response language regardless
  of context language. Put requested text in another language in a code block or block quote.
