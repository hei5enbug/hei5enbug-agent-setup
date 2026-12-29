# Implementation execution

Implementation means changes to code, tests, configuration, scripts, skills, instructions, and documentation
that implement an agreed change, including integration fixes. The main session is the coordinator: it keeps
requirements, investigation, planning, design decisions, review, and the final report. Writing a plan the user
requested also stays in the main session, and a technical design draft goes through the `design` capability. Choose
main or worker ownership under the session delegation rules; main-owned implementation is allowed and uses the same
acceptance checks.

The session rules still own high-level reasoning, clarification, and permission decisions. Before delegating
implementation, including UI or design work, to a worker or designer, also read
[implementation delegation](implementation-delegation.md).

## Task preparation

Before the first implementation change, have an executable task assignment for every change.
For substantial work, apply [work efficiency](work-efficiency.md) to required results, optional follow-ups,
stop conditions, and check-evidence reuse. Keep these fields with the existing assignment.

| Starting condition | Required action |
|---|---|
| Complete existing plan | Verify its scope, prerequisites, and worker assignments against current evidence; reuse unchanged parts. |
| Plan lacks execution detail | Add ownership, dependencies, parallel conditions, model/effort policy, and checks before editing. Preserve its accepted design. |
| No plan | Prepare a compact execution plan in the session's native task facility or the conversation. Create no plan directory unless requested. |
| Material requirement or design decision remains open | Investigate and resolve it in the main session before dispatch under the clarification rules. |
| Existing assigned worker | Follow "Assigned workers" in implementation delegation. Report a missing decision or conflict to the coordinator, and never start another planning workflow. |

When a ticket, an accepted plan, or your own earlier scope summary lists work items for the task, compare the
user's instruction with that list before the first change. An item the instruction does not mention is a
result-changing ambiguity, not a sign that it is out of scope: ask one question with these options in this order,
include now, defer within the same ticket, split into a new ticket, or drop, and change nothing until the user
answers. When the user explicitly narrows the scope, ask nothing and record each excluded item with its destination.

This preparation is not a requested implementation plan. It runs no planning or design skill, no six-stage
planning workflow, and no independent validation.

When a request is clear, make the change it asks for and only these follow-on edits: existing text or tests that the
change made false, and text that a repository rule requires for something the change adds, such as a new command or
option. Add no other design, tests, implementation, documentation, or planning that the request did not ask for.

Prepare the fewest tasks that give clear ownership. One cohesive task uses one owner. Never split work or batch
unrelated reads merely to fill slots.

At any point, ask the user before assigning a change to a tracked file outside the request or the accepted plan,
such as a shared file that no task may edit. Wait for the answer, and make no such change without approval.

## Reuse check

- Skip this check and leave ADRs unopened when the change needs no new persistent structure.
- Before adding a table, column, flag, configuration key, bucket, folder, queue, or record file format, check the
  [decisions that govern it](repository-guidance.md#decision-sources) and reuse a structure if it fits. When the
  request or assignment gives the identifier or fixes the kind, location, and type of the addition, check the
  decisions and skip the search for alternatives.
- Stop before writing a new or reused structure that conflicts with a recorded decision, even when the decision is
  conditional and the new request appears to satisfy the condition. Ask the user to explicitly confirm replacing
  it. Send all pending decisions in one call to the [host's question tool](asking-the-user.md), or ask the
  coordinator in a delegated or handoff session. Record the approved replacement before implementing, following
  [Decision records](repository-guidance.md#decision-records).
- If no existing structure fits and no decision conflicts, the coordinating or top-level session can proceed
  without asking. As you compare candidates, save the name of each existing candidate and the requirement it
  cannot meet. Carry each pair into the pull request description or final report. When the request already
  specifies the structure, give a short reason for the addition and explain any existing candidates the request
  asks you to address.
- When the report or description owes reasons for known candidates, write each as a bullet with the candidate
  in backticks, an em dash, and the requirement it cannot meet. Run `text_review.py check` with the applicable
  `--kind` and one `--reuse-candidate NAME` for each candidate saved during comparison.
- Before the final report, follow [Decision records](repository-guidance.md#decision-records) for a decision made
  during implementation that governs future work. Adding a structure to fulfill a settled request alone calls for
  the rationale in the report.

## Comments

- Add comments or docstrings only when a tool, a plugin rule, or public API documentation requires them.
  Keep tool directives and required test descriptions and phase markers.
- Use the export list to identify public names. In modules without one, use user documentation committed at turn
  start and keep existing docstrings. Give each new public API a docstring and list it in the module's exports if
  it has an export list.
- Remove unneeded comments and docstrings from the function or block whose code you change. Leave the text and
  code in untouched functions or blocks as they were.
- Explain a lasting workaround in the affected area's design document or existing decision record under `docs/`.
  State what causes the problem and what constraint prevents the normal path from working. Code, comments,
  and docstrings never cite documentation.
- Confirm a new decision that will apply to future tasks with the user before recording it in the repository's ADR
  directory or `docs/adr/`. Leave task-only decisions unrecorded.

## Assignment fields

Each assignment states:

- Task ID and the concrete result
- Allowed edit paths and protected paths
- Prerequisites and shared-resource exclusions
- The kind, location, and type of each agreed persistent addition, when the assignment calls for one
- When the SQL addition scope is settled and can be listed, use a `SQL additions:` field in the worker
  assignment. List tables as `table`, columns as `table.column`, or `table.*` when the table is fixed and
  the column name is for the worker to choose. Use `SQL additions: none` to prohibit SQL additions.
- Decisions field quoting each decision the user or coordinator already made that constrains the task, with where
  it was made. Write `Decisions: none` when there are none.
- Verification and completion evidence; a read-only result starts with the status and path coverage that the
  scout definition sets
- The selected model ID and effort
- The skill the worker must load, only when the task names one

For main-owned work, keep these fields compact and retain the main session's current model and effort.
Worker model checks and readiness calls apply only when delegating; do not perform them for direct work.

## Acceptance

Use the [check-evidence rules](work-efficiency.md#check-evidence) when accepting results and choosing integration
checks. The main session checks scope, correctness, regressions, and test evidence for all work, including its own.
A check that mutates tracked files is implementation work and needs an owner. A failed assigned check is a failure
even when the cause lies outside the task.

Before reporting the work finished, and before each commit or push, list every check that the project instructions
or a skill you used or changed require for this change, such as an evaluation, a test run, or a final review, and
show each as done, or as not done with its reason. Never waive one by your own judgment of the change's size or kind.
Do not commit or push while one is not done unless the user agrees after seeing that list.
Before each push, read [whole-suite evidence](push-evidence.md).

For a change that can alter what a user sees, clicks, or types in a desktop, mobile, web, or terminal interface, or when
the user asks for a check on the running program:

- Operate each changed behavior in the running program the way a user would and capture the result
  before reporting the work finished. When the user has the program open, or operating it could change the user's data,
  use a separate copy with its own data. Without such a request, a change that cannot alter the interface, such as a
  document or an internal cleanup, needs no such check.
- When one way to operate the program is unavailable, use another that works, such as the project's own driver that
  starts and operates the interface, a suitable browser or automation tool or library, or the operating system's input
  and capture functions. Use a computer-use tool, such as the one of Codex, Orca, or the operating system, as the last
  resort. Installing a tool or library follows the existing approval rules. A tool the user declined stays unused; the
  others remain available. Pass a check to the user only when no way is left, and name each way and why it failed.
- When a report says an interface behavior works, name only behaviors operated on the final build. List each changed
  behavior that was not operated as not checked, with the reason. A test that starts the real program, operates its
  interface, and captures what the interface shows counts as operating it; report any other passing test only as a test
  result.
- When the user named a product or a design as the reference for the interface, compare the captured result with that
  product's real screen or that design before the report, and list the differences that remain. When its real screen
  cannot be reached, say that the comparison was not made.

## Unfinished agreed items

While an agreed item of the task's ticket or plan is not done, open every later report with it: the first sentence
names the item, says it is not done, and gives its decided destination, and the results follow. State it again at
each later milestone of the same ticket, such as a pull request description, a QA or approval report, and a closing
proposal. Before proposing to close a ticket, list each agreed item as done or not done, and do not propose closing
while one is not done unless the user decided where it goes.
