# Implementation delegation

Read this file before delegating implementation to a worker or designer, after
[implementation execution](implementation-execution.md). The current host's agent rules own its worker tool, pinned
model, and configuration evidence. An assigned worker receives the "Assigned workers" section below in its session
instructions or assignment and does not read this file.

A text- or style-value-only edit that keeps layout and component structure may go to the implementation worker
instead of the designer.

## Worker assignments

Every worker assignment also tells the worker that it is an assigned worker, that other workers may be editing the
workspace, and that it must preserve their changes. A repository execution plan records these fields once.
Each worker prompt carries only its own task and the context that task requires. Point to files and line ranges
instead of pasting their content.

When a worker's task names a skill, its assignment states the skill name and tells the worker to load it with the
host's skill mechanism before the work the skill covers and to follow it instead of doing that work by hand. An
assignment that names no skill says nothing about skills.

## Scheduling

Track each task as `pending`, `running`, `done`, or `blocked` with the host's existing task facility or the
conversation. Add no persistent task database. A task becomes ready only after its prerequisites pass the
coordinator's acceptance check and its edit paths and resources are free. Acceptance requires the task's
assigned verification to pass. Never put a task and its prerequisite in one assignment. Tasks that only share
files may go to one worker in sequence.

Launch independent ready tasks together under the [shared delegation rules](session/common.md#delegation).
Queue any excess task and dispatch it when a slot and its resources are free. Never ask to raise the host limit.

Never overlap conflicting ownership. Shared files, lockfiles, generated outputs, databases, ports, or build
directories make tasks sequential unless the plan supplies independent resources for each task. Disjoint
files alone do not prove independence.

## Parallel runs

- Compare the planned peak across the whole request with the memory recommendation from the prompt. Ask once only
  before that launch if the planned peak exceeds the memory recommendation and the user gave no choice: give the
  recommended number and its memory reason. Offer to run all at once, use the recommendation, or use another number.
- If the peak exceeds the memory recommendation, read [remote compute](remote-compute.md) and combine any questions.
- Record an explicit choice from the prompt or the answer before launching. Use
  `python3 <Source directory>/scripts/parallel_limit.py choose --session HOST:SESSION` with the parallel choice
  session from the prompt. Add `--limit <n>` for a number or `--unlimited` to run all at once.
- Keep the choice and whether the first parallel launch has happened across compaction and automatic continuations.
  Ask no parallel question after that launch, even if a later batch grows or memory pressure rises. The next user
  prompt starts a new choice.

## Review and integration

A worker's valid result does not need a duplicate run merely because ownership changed.

Review each worker's returned changes and evidence before releasing dependent work. Treat findings and suggestions a
subagent returns as proposals: act on one only when its evidence convinces you and the goal needs it. Accept delegated work only
when the host record, or the enforcement the host's agent rules name (such as the mod's role pinning or the role
runner's verification), shows the selected model and effort for every turn that edited it. The main session may make
integration fixes when it owns those paths; otherwise wait for the current worker to stop before transferring
ownership. Never run a shared build while workers mutate its inputs or output directories.

For an assignment that named a skill, also check the worker's host record for the load of each named skill, as for
the model and effort. Where the host keeps a record, run
`python3 <Source directory>/scripts/skill_load_check.py --record <host record> --result <result file> --skill <name>`
with one `--skill` for each name. A result whose record shows no load of a named skill, or whose result lists none,
is not accepted: handle it as a failed acceptance check.

## Failure and recovery

On failure, hold dependent tasks and preserve completed work. Diagnose and settle the correction in the main session.
Resume or replace a worker only after the previous owner has stopped, and give the new owner the current diff and
the revised task.

On a delegation failure, apply the session fallback rule. Stop the affected worker before taking ownership,
inspect its partial diff, and continue the remaining authorized work through the host's named fallback route, or
in the main session when there is none. Do not accept an
unverified worker result as complete. Keep completed checks only while their inputs remain unchanged.
Do not repeatedly retry a known quota or capability failure; reconsider only after evidence of a change.
Fallback never bypasses a missing user decision, permission restriction, or failed acceptance check.

## Model and effort

For delegated implementation, use the model ID and effort that the host's agent rules pin. Never look up a
newer release, follow a provider alias, or substitute another worker model at runtime, except through a
fallback route that the host's agent rules name; the repository updates its pins when it changes. If the pinned
model or effort is unavailable, use that named fallback route or else the session fallback instead of selecting
another worker model.

Record the pinned model ID and effort in each worker assignment, and reuse them for that run.

Inspect only relevant non-secret configuration fields. A requested setting alone is not evidence of the
effective setting. The minimum evidence is the explicit invocation or pinned definition, a host record naming
the actual model, and the effective effort under the host's documented configuration precedence. A missing
capability, an unexpected override, or unverified effective settings stops delegation, not authorized main work.

When launch metadata is insufficient, use a readiness-only assignment only if the host can send a follow-up to
the same worker while preserving or explicitly reapplying its verified settings. Verify the host record, then
send the implementation assignment. Without that continuation or reliable configuration evidence, skip this
path and use the session fallback. A worker's unsubstantiated self-report never replaces host evidence.

Recheck after a resume, an override change, a substitution warning, or a host configuration change. A mismatch
stops the affected worker. Reuse verified settings while their inputs remain unchanged; do not repeat readiness
calls before every edit.

## Assigned workers

An assigned worker executes its task directly and never acts as a coordinator.

- Reuse persistent structures that fit, including generic tables and JSON fields for data or record links. If none fits
  and the assignment names no addition, ask the coordinator before editing. Say why each candidate falls short,
  propose a new design (kind, location, and type), and await the decision. Use `orca orchestration ask` or a Herdr message.
  Before a named addition (identifier or kind, location, and type), read the [Reuse check](implementation-execution.md).
- Never prepare a plan, start a planning or design workflow, request plan review or independent validation, or
  start another agent.
- Edit only the allowed paths, leave protected paths untouched, and preserve changes made by other workers.
- Never widen scope, choose a new design, or change model or effort. Report missing or conflicting decisions to the
  coordinator.
- Run only the assigned checks, with the isolation flags the assignment gives.
- For a readiness-only assignment, make no edit and report readiness.
- When the assignment names a skill, load it first with the host's skill mechanism, follow it instead of doing its
  work by hand, and list each skill you loaded in the result. When it cannot be loaded, stop, make no edit that
  the skill covers, and report the missing skill to the coordinator as a blocker.
- Return the changed paths, check results, and remaining blockers.
