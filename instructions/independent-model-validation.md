# Independent model validation

Use this English file as the single canonical source for independent validation of implementation plans,
technical design documents, RFCs, issue bodies, and completed implementation changes.

## When to review

Run independent validation automatically exactly once per request, in its final stage after all other work is finished.
Review the combined result of every worker and the main session, also when parallel subagents did the work. For a requested plan, design, or RFC, that is the complete draft. For a request that files
or rewrites one or more issues whose proposals change
behavior, a public contract, or several components, it is the bodies of all those issues as one complete draft,
reviewed before the first write to the tracker with the owning files as evidence. For implementation, it is the final
change with its passing checks when behavior, public contracts, security, concurrency, migrations, or several
components materially change. Skip routine small edits unless the user requests review. A change made to fix performance or resource use, or one that
changes how much work a code path does, is never a routine small edit.

Any earlier review, such as one of a single worker's change or of an intermediate draft, runs only when the user
approves it for that deliverable: name the reviewer model and reasoning effort in one short question and wait for
the answer. Finish all work independent of that answer first. When the user declines, or the session cannot obtain
an answer, skip that review, write nothing about it inside the deliverable, and do not ask again for the same draft.
An assigned worker, and a skill run inside a larger request, never runs its own final review; the coordinating
session runs the one final review. If the required reviewer is already known to be unavailable, report the
limitation and finish without a call.

## Reviewer selection

Use exactly one role for the final deliverable. A request ending in code uses the implementation row even
when it also included a plan.

| Deliverable | Role | What it checks |
|---|---|---|
| Plan, design, RFC, or issue body | `challenger` | Unsupported or wrong judgments, missed alternatives, and contradictions, with evidence |
| Implementation change | `qa` | Each acceptance condition against the specification and tests, with severity and a traced reproduction path for defects |

Use the actual authoring model family. Code that a delegated worker wrote belongs to that worker's model family.
If both families materially contributed, record their contributions and use the final authoring family. Treat the
result as hard when the worker decision selected a hard cell or the plan went through the advisor.

| Authoring family and difficulty | Challenger | QA |
|---|---|---|
| Claude, default | `gpt-6.1-terra` / `high` | `gpt-6.1-sol` / `high` |
| Claude, hard | `gpt-6.3-astra` / `high` | `gpt-6.3-astra` / `high` |
| GPT, any difficulty | `claude-opus-5-6` / `high` | `claude-opus-5-6` / `high` |

Run `role_runner.py <role> --author-family claude|gpt --assignment <file> --result <file>`. Add `--hard` when
the hard condition applies. The runner selects the pin and verifies the actual model and effort from host records
and its write limit. Neither role has a fallback. The listed Astra pins run without model approval under
[Astra use](model-routing.md#astra-use). The approval rule for earlier reviews still applies.
Do not enable extra billing or change authentication to make validation available.

Give the selected role the frozen intent, authoritative evidence, and complete result. The decision role reads
the sources in place and runs no tests. The change role runs checks on its scratch copy of the current worktree,
with the original repository read-only, or through the runner's remote command on a copy of the same content. Pass
`qa` its check commands with `--remote-plan` as [Child runs](remote-compute.md#child-runs) says. Include necessary
untracked files, the accepted scope, full diff, check commands and results, relevant paths, callers and consumers of
changed contracts, and relevant baseline measurements.
The authoring session keeps all final decisions.

When an implementation change can alter what a user sees, clicks, or types in a user interface, or the user asks for it,
give `qa` tools to operate the program and to run each required check that its sandbox blocks. Write a JSON file with one
`mcpServers` map that names only those servers, each with `command` and optional `args`, or `url`, and no other key, and
pass it with `--qa-mcp <file>`. Every other MCP server stays off.

## Review checks

Zero findings is a valid result. Report only findings you are confident are real, each backed by evidence, for every
deliverable:

- Missing requirements or acceptance criteria
- Contradictions and materially ambiguous wording
- Unsupported assumptions
- Unnecessary abstractions, speculative extensibility, unrelated refactors, or excessive dependencies

For an implementation plan, also check:

- Incorrect dependency or execution order
- Steps that are not executable or verifiable
- Needless execution slices or unsafe parallel claims

For completed implementation, also check:

- Correctness, regressions, permission boundaries, and failure handling
- Missing acceptance checks or unsupported claims of successful verification
- Integration conflicts, unsafe concurrency, and incomplete main-session fallback
- Side effects: trace each changed function, contract, schema, or setting to its callers, consumers, stored data,
  and deployment configuration, and report only effects reached on a traced path
- Compute and resource efficiency at a realistic input size: repeated expensive work inside loops, N+1 queries or
  calls, unbounded scans or loads, memory that grows with input, and run time against a given baseline

For a technical design document or RFC, also check:

- Current-state discussion that does not support a target decision
- Missing or imprecise contracts, constraints, alternatives, or material trade-offs
- Unrequested implementation steps, low-level detail, or extension points

## Execution boundary

This is one validation pass, not a debate. Do not ask the reviewer to revise its answer, invoke another
reviewer, or repeat validation after finalization. A failed or unavailable reviewer does not authorize a
second model call. A declined earlier review authorizes no substitute independent review. Routine author
inspection and required tests still run; never label them independent validation.

If the required model, effort, write-limited execution, or model runner is unavailable, do not substitute
another configuration or present author inspection as independent review. A role runner exit code 3 or 4
means the same. Finish work that does not depend on the reviewer and report that independent validation was
not performed and why.

An attached tool acts only on a separate copy of the program built from the final sources, with its own data, and never
on a program or data the user has open. A server you write or configure accepts only that copy as its target. For a tool
that cannot be limited this way, such as a general computer-use tool, name the copy in the assignment as the only allowed
target, and check the run's recorded calls before accepting the result. The assignment names the copy, the tools, and the
behaviors to operate. When one tool is unavailable, attach another that works, such as the project's own driver that
starts and operates the interface, a suitable automation tool or library, or the operating system's input and capture
functions; a computer-use tool is the last resort. Installing one follows the approval rules, and a tool the user declined
stays unused.

## Finalization

The authoring session checks every finding against the frozen scope and authoritative evidence and sorts it
into fix now, worth considering, note only, or rejected, each with a one-line reason. A finding without a traced
reachable caller or input path is a possibility, never fix now, until traced. A finding is fix now only when its
evidence convinces you and the goal needs the fix; a reviewer's severity alone is no reason, and a request for design,
tests, or checks beyond the goal is rejected. Apply supported fix-now corrections once. Do not run another model review
after the corrections.

Report the result in the reply, never in the deliverable. When the review ran, give one line with the link or path
of the review result, such as the reviewer's result file or the comment that holds the findings, and state each
finding left unresolved. Give no reviewer model, effort, pass count, finding categories, or safety proof. For a hard
Astra run, the only exception is one line with the actual model, effort, and reason for the hard classification.
When validation could not run or the user declined it, state that, and why, in one line.

When no working tool could be attached for operating the program, or none for running its blocked tests, or the reviewer
left a check undone for another reason, the first lines of the final report name what was missing, each check that was not
done, and the reason, before any result of the review. This is an exception to the one-line statement above.
