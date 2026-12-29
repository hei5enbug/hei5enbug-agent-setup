# Orca worktree groups

Read this before starting work in Orca on a task that changes more than one repository, and before a later session
joins such a task. When the app is Herdr, follow "Groups" in [Herdr sessions](herdr-sessions.md#groups) in place of the
Orca commands here. A group is every Orca worktree created for one ticket or issue, identified by its key or link, or
for the current request when there is none. Every worktree sits under its own repository's workspace, or under the Orca
folder workspace the user names for the ticket, never under another repository's worktree; the ticket ties the group
together, not Orca's lineage. A single-repository task follows [cross-repository work](cross-repository.md) alone.

## Grouping

- The coordinator is the session that starts the task, wherever it runs. Which repository deploys or merges first
  decides that order, not the coordinator.
- Tie every member that has an Orca workspace, the coordinator's own worktree included, in three ways: `--reference
  <issue link>`, a display name `<repository folder> · <ticket key>`, and one orchestration Run whose objective is
  `<ticket key> <summary>`. The full issue link needs no Jira connection; add it to a worktree created without it with
  `orca reference add`. When attaching still fails, keep the ticket key in the branch or display name and report the
  failure. A member with a Git-only worktree has no Orca reference or display name: its branch carries the ticket key,
  and the coordinator's status table and a message to the task's Run record its path and branch.
- Before creating anything for a ticket, look for its group: `orca reference find <issue link> --json`, where a bare
  ticket key works only while `orca jira connection --json` reports `connected: true`, and, when that lists none,
  `orca worktree list --json` for a display name or branch that contains the exact ticket key, not a longer key that
  begins with it, and `git worktree list --porcelain` of each repository in the task for a branch with the exact key,
  because a Git-only worktree is not in Orca's list. Find the Run with `orca orchestration run-list --json` by its
  objective: the ticket key, a space, and the summary; a longer key that only begins with the same characters is
  another ticket. When no Run exists, the coordinator creates it with
  `orca orchestration run-create --objective "<ticket key> <summary>" --json`.
- Choose the branch and base for each other repository's member as in step 2 of cross-repository work. When the
  coordinator's native implementation subagent does the member's work, create its worktree with the standalone command
  `git -C <clone path> worktree add <path> -b <branch> <base>` at a path outside every checkout, as "Session
  placement" in [cross-repository work](cross-repository.md#session-placement) says, with no Orca workspace. Set the
  model and effort on the launch and name the worktree path in the assignment. Give the subagent no agent terminal.
  The coordinator relays its questions, contracts, and results through the Run under the coordinator's identity.
- For a member that will run in an Orca worker session, create the worktree under its repository's workspace with the
  standalone command `orca worktree create --repo id:<repoId> --name <branch> --base-branch <base> --parent-worktree
  id:<repoId>::<clone path> --reference <issue link> --agent <host> --model <id> --effort <level> --json`, or with
  `HEI5ENBUG_WORKSPACE_FOR=session` before it when the agent starts in a later step. Apply step 4 of cross-repository
  work, confirm the branch in `orca worktree list`, and set the display name. Start the member once its branch is
  final. When a Git-only member later needs an agent session, start it in that worktree as the case "The worktree has
  no entry of its own" in cross-repository work says, without creating a second worktree.
- Start an Orca worker session only when the user requests it or the work requires another execution environment.
  Start it as a worker of the Run so it can ask and report:
  `orca orchestration worker-start --worktree path:<worktree path> --agent <host> --model <id> --effort <level>
  --run <run id> --task-title "<ticket key> <repository>" --spec-file <brief file> --json`, with the brief written as
  step 6 of cross-repository work does. A member makes a bounded change and reports through the Run, so `<id>` and
  `<level>` come from the implementation worker row of "Session placement" in
  [cross-repository work](cross-repository.md).
- A later session that joins creates its worktree the same way as an Orca worker member, with `--agent <host> --model
  <id> --effort <level>` from the table in "Session placement", hands off as cross-repository work does, and tells the
  coordinator through the Run.
- Start a member only when it can finish its part without waiting on another member. When its part needs a contract,
  schema, API, or decision that another member has not shared in the Run yet, record that dependency in the status
  table. Create its worktree and start its work only once the item is shared in the Run. When working in parallel,
  start members without such a dependency together. When low memory denies a start, follow the low-memory rule in
  [Session placement](cross-repository.md#session-placement).
- When the user names an Orca folder workspace to group a ticket's worktrees, that folder is the parent instead of the
  repository's workspace: `--parent-worktree folder:<id>` on `orca worktree create`, or on `orca worktree set` for an
  existing worktree. Without that naming, use the repository's own workspace.
- One coordinating session may cover several tickets; each ticket has its own reference, names, and Run.
- A repository whose part is done in its main checkout cannot be a member. Leave it there, name it in the
  coordinator's status, and move the work to a worktree only when the user asks.

## Sharing

- A member shares, as soon as it knows, anything another member's work depends on: a contract, schema, or API change,
  a decision, a pull request link, a deployment or merge order, or a blocker. It never shares routine progress.
- An Orca worker sends it with `orca orchestration send --to @all --subject <topic> --body <text> --json`, which reaches
  the other members, and with no `--to`, which reaches the coordinator's Run. The coordinator sends to one Orca worker
  with `--to dispatch:<id>`. An Orca session outside a Dispatch sends to `run:<run id>`. Use a terminal handle only for the
  answer below or for a direct [handoff for one result](cross-repository.md#handoff-for-one-result). That mailbox is
  lost when the terminal closes. Never type a shared change into another session's input line. Any terminal send
  follows "Messaging another session" in [cross-repository work](cross-repository.md).
- A member that needs another member's answer to continue asks the coordinator and ends its turn. An Orca worker runs
  `orca orchestration ask --question <text>`, and the coordinator answers with
  `orca orchestration reply --id <message id> --body <text>`. `ask` fails outside a Dispatch, so an Orca session outside a
  Dispatch sends `orca orchestration send --to run:<run id> --from $ORCA_TERMINAL_HANDLE --subject "Question: <topic>"
  --body <text> --json` and waits with `orca orchestration check --terminal $ORCA_TERMINAL_HANDLE --wait --timeout-ms
  1800000 --json`, in the background when the host notifies on background completion; the coordinator answers it with
  `orca orchestration send --to <that member's terminal handle> --subject "Answer: <topic>" --body <text> --json`
  while that terminal waits. The coordinator answers only when the answer follows from the task or the user's
  instructions; otherwise it asks the user.
- Before each next step, a member reads its new mail when Orca woke it with mail, and acts on any shared change first.

## Status

- The coordinator keeps a table of the members: repository, worktree, branch, pull request, checks, and open blockers,
  and for a member not started yet, the item it waits for. For a Git-only member the worktree is its path.
- It updates the table on events, such as `worker_done`, a question, or a shared change. It reads an Orca worker with
  `orca orchestration worker-read` only after a long silence and never polls continuously.
- It never answers a member's approval prompt or a question meant for the user; it reports it to the user.
- Before the coordinator stops, for example at a usage limit, it writes the table into a resume note under
  [pause and resume](pause-and-resume.md), so a resumed session continues from it.
- A member is finished when its final report or `worker_done` says nothing is left.

## Cleanup of finished members

Any session of the group removes its finished worktrees when its task ends, as "Cleanup when the task ends" in
[Orca worktree status](orca-worktree-status.md) says, whichever session started them. When a member finishes in an Orca
worker session the coordinator started, the coordinator ends that session at once as the paragraph below says.
The Orca status hook checks the child worktree the coordinator created for a member that ran in its own session.
Follow "After the handoff" in [cross-repository work](cross-repository.md) for the hook's removal checks and the closing
rule for a handoff for one result.
When the coordinator itself finishes, it sweeps the whole group once more for a finished member the hook left or missed,
by the same checks and steps. When the coordinator started a member in a main checkout, stop only the member's
background work, processes, and terminal. Keep the checkout and its default branch.

Before the coordinator closes a worker's terminal, have the worker stop its own background work, such as background
shell tasks and monitors, and confirm none remain. Confirm that the terminal has no open question, approval prompt,
or typed input. Afterwards confirm that no terminal, process, or listener of the member remains, and report each item
closed.
