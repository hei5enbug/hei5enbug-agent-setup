# Orca worktree status

Read this before the first file change of a task in a session that runs in an Orca terminal, which
`ORCA_TERMINAL_HANDLE` marks, and again before that task's final report. Keep the session's Orca worktree and tab
named for its task, and remove the finished child worktrees it leaves behind.

No hook or session writes a board status, a worktree comment, or the unread flag on its own; the user sets them, or
approves such a write in a request, such as the resume note of `session-triage`. The one exception is `completed` in "Cleanup when the task ends". Orca itself notifies the user when a session asks a question.

Find the worktree with `orca worktree current --json` and name it with
`orca worktree set --worktree id:<worktree id> --display-name <name> --json`. These flags change only Orca metadata,
never files, Git state, or a running terminal. Never update a worktree created for another session's task.

## Name

Set `--display-name "<repository folder> · <suffix>"` when the task reaches its first file change, and again when the
work moves to another ticket or branch in the workspace, in a main clone too.

- `<repository folder>` is the last path component of the repository's path in `orca repo list --json`, unchanged. A
  child worktree uses its repository's folder, not its own.
- `<suffix>` is the task's ticket key, or the current branch when the task has no ticket. In a main clone it is always
  the current branch, because several sessions share the clone and a ticket key would name only one session's task.
- Set it only while the worktree shows `displayNameMode: automatic`, already carries a name in this format whoever set
  it, or still carries the name this session last set; any other name is the user's, so keep it. A workspace with no
  Git branch keeps its name.

## Tab title

At the same events as the display name, and in the main clone too, set the session's own tab title with
`orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "<ticket key> <short summary>" --json`, or a short
task name without a ticket. In the main clone the tab title is the only place that names the task. The plugin hook
shows the session its last set title with each prompt: when a prompt asks for work the title does not name, retitle the
tab before starting it, and keep a title the user said they set by hand.

When the plugin's Stop hook names a name or tab title command, run it and end the turn without repeating the reply. It
asks for a tab title once, at the end of the first turn that ran a tool, and for a name when a branch change leaves a
branch-named `<repository folder> · <branch>` stale; a name with a ticket key stays until the session moves to another
ticket.

## Cleanup when the task ends

Before its final report, check each child worktree of the session's own repository and each worktree, in any
repository, of the task's ticket group, whichever session started it. The group is every worktree that carries the
ticket's issue link as a reference or its exact key in its display name or branch. Run both lookups of "Grouping" in
[Orca worktree groups](orca-groups.md), the reference lookup and the exact-key search, and check the worktrees of
both, even when the reference lookup finds some. A task with no ticket checks the repository's child worktrees.
The sender of a [handoff for one result](cross-repository.md#handoff-for-one-result) also checks the child worktree
where it started the delegate once the delegate's terminal is closed.
Never remove a main clone, the current worktree, a worktree with child worktrees, or a remote branch.

A worktree is finished when it has no terminal or only never-used shell terminals, and either its base holds the
content of every commit of its branch, including commits applied under another hash, or its branch is pushed.
To confirm it is pushed, run `git fetch` and confirm `git rev-list --count @{upstream}..HEAD` is 0. A branch with no
upstream fails that check. For a finished worktree:

1. Confirm that `git status --porcelain` is empty and that `git status --porcelain --ignored` lists only regenerable
   caches or build output, such as `__pycache__`, `.pytest_cache`, or `node_modules`.
2. List its terminals with `orca terminal list --worktree id:<worktree id> --json`. Close them with
   `orca terminal close --terminal <handle> --json` only when each is a never-used shell as defined in
   [cross-repository work](cross-repository.md#starting-an-agent-in-a-terminal). If any terminal fails that check,
   keep the worktree and its terminals.
3. Confirm that no process has its working directory inside, for example with `lsof -d cwd -Fpn`, and that
   `orca ports --worktree id:<worktree id> --json` lists no listener. Stop a process that the worktree's own session
   started. Closing a terminal does not stop a process that detached into a session of its own, such as a daemon or a
   container.
4. Remove the worktree and its local branch with `orca worktree rm --worktree id:<worktree id> --delete-branch --json`.

A process that is left keeps the worktree and its branch in place, and the report names it. A worktree that is not
finished or fails a check stays as it is, with no question, and the report lists it with the reason, such as a commit
that is not pushed or the failed check.

In a main clone that the session worked in, once its work is finished, meaning committed and pushed with nothing
uncommitted, return the clone to its default state: `git switch main`, then `git merge --ff-only @{upstream}`, then
`orca worktree set --worktree id:<worktree id> --display-name "<repository folder> · main" --json`, because the name
the session set keeps showing its old branch until it is set again. Do this only when no other
agent session runs in the clone: `orca terminal list --worktree id:<worktree id> --json` lists no terminal other than
`$ORCA_TERMINAL_HANDLE` that runs an agent, and `lsof -d cwd -Fpn` shows no other agent process inside it. Otherwise
leave the branch as it is and report that in the final report. A worktree created for the task is removed by the
steps above instead.

Then set `completed` with `orca worktree set --worktree id:<workspace id> --workspace-status completed --json` on each
workspace in that scope that the session keeps and that has no terminal of any kind, so no Claude Code or Codex
session and no shell, and no uncommitted or unpushed change, such as a main clone or the ticket's folder. Orca stores
any status id without checking it: when a worktree of the same repository already carries an id other than `todo`,
`in-progress`, `in-review`, or `completed`, the board is customized, so leave its status unchanged. A plugin hook
denies `completed` for a worktree with uncommitted or unpushed work. The report names every worktree the session
checked: each removed one, and each kept one with its reason.
