# Orca worktree status

Read this before the first file change of a task in a session that runs in an Orca terminal, which
`ORCA_TERMINAL_HANDLE` marks, and again before that task's final report. Keep the session's Orca worktree and tab
named for its task, and remove the finished child worktrees it leaves behind. In a Herdr terminal, follow "Tab title and
cleanup" in [Herdr sessions](herdr-sessions.md#tab-title-and-cleanup), which names the parts of this file it uses.

No hook or session writes a board status, a worktree comment, or the unread flag on its own; the user sets them, or
approves such a write in a request, such as the resume note of `orca-session-cleanup`. The one exception is `completed` in "Cleanup when the task ends". Orca itself notifies the user when a session asks a question.

Find the worktree with `orca worktree current --json` and name it with
`orca worktree set --worktree id:<worktree id> --display-name <name> --json`. These flags change only Orca metadata,
never files, Git state, or a running terminal. Never update a worktree created for another session's task.

## Name

The hook sets `--display-name "<repository folder> · <suffix>"` at the first prompt, after a worktree create, and
after a turn that ran `git checkout`, `git switch`, `git commit`, or `git branch`. Set the name at the first file
change if it still needs one, and when the work moves to another ticket or branch.

- For every worktree, start with the repository folder from `orca repo list --json`. Use the repository name from
  that clone's `upstream` remote only when the folder is exactly that name, a dot, and one nonempty component
  without a dot. Read only `upstream`. Decode the last nonempty URL path segment (after the colon for scp syntax)
  and strip one trailing `.git`. Keep the folder name if the URL is missing, unreadable, or invalid.
- On the next prompt, update the old folder prefix once, keeping any ticket key. Compare default names against
  the actual worktree folder.
- `<suffix>` is the task's ticket key, or the current branch when the task has no ticket. In a main clone it is always
  the current branch, because several sessions share the clone and a ticket key would name only one session's task.
- Change an automatic name, a name in this format, the name this session last set, or a fixed name equal to the
  worktree folder, branch, or last branch segment. Compare those defaults without regard to case and read slashes in
  the branch as hyphens. Keep other fixed names and the names of workspaces with no Git branch or another agent session
  in a terminal.

## Tab title

At the first file change and when the work moves to another ticket or branch, set the session's own tab title with
`orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "<ticket key> <short summary>" --json`, or a short
task name without a ticket. In the main clone the tab title is the only place that names the task. The plugin hook
shows the session its last set title with each prompt: when a prompt asks for work the title does not name, retitle the
tab before starting it, and keep a title the user said they set by hand.

Run a naming command the hook gives when its write fails. At Stop, run any requested commands and end the turn
without repeating the reply. The Stop hook requests a tab title once after the first turn that ran a tool. It keeps
a name with a ticket key until the session moves to another ticket.

## Cleanup when the task ends

The Orca status hook checks finished work during the task. When a child started with a goal has reported its
completion to the starting session, run `python3 <plugin-root>/scripts/orca_session_exit.py --goal-finished` in
the child's Orca terminal and end the turn. The helper confirms the agent exited before requesting cleanup for
a worktree recorded by the starting session. Right after a successful stage-ending command, such as a push or a
merge, the hook checks the Git-only items it recorded, without waiting for the turn to end. At turn end, it also
checks idle workspaces in the session's repository or ticket group. It reuses an unchanged item's fetched-base
analysis for up to 30 minutes, rechecks kept items at most once every 30 minutes, and reports the check that kept them.

Before its final report, check the items the hook left, including each child worktree of the session's repository
and each worktree in the task's ticket group, whichever session started it. The group is every worktree that carries the
ticket's issue link as a reference or its exact key in its display name or branch. Run both lookups of "Grouping" in
[Orca worktree groups](orca-groups.md), the reference lookup and the exact-key search, and check the worktrees of
both, even when the reference lookup finds some. A task with no ticket checks the repository's child worktrees.
The sender of a [handoff for one result](cross-repository.md#handoff-for-one-result) also checks the child worktree
where it started the delegate once the delegate's terminal is closed.
Never remove a main clone, the current worktree, a worktree with child worktrees, or a remote branch.

For each [shell this session recorded](cross-repository.md#shell-terminals-created-by-this-session), including shells
in main clones, retry `close-terminal` once the shell's work is done. Leave a terminal open when its ownership or
idle-shell check fails or it was kept for the user. The status hook also tries the recorded shells at turn end.

For a group member assigned to a subagent, confirm in the coordinator's status that the member is finished before
removing its worktree or marking it `completed`.

A worktree or local branch is finished when these checks pass. Keep the item if a required check cannot be read.

1. Fetch the remote once and use its fetched PR target as the base, or the fetched remote default branch when
   the PR cannot be read. In a clone with remotes `origin` and `upstream` whose URLs name different repositories (a
   fork clone), the remote is `upstream`, the PR is the one from the fork owner's branch in the `upstream` repository,
   and the check never falls back to `origin`: when `upstream` cannot be fetched or read, the check is unreadable and
   the item stays. Confirm that the base contains all of the item's work, including equivalent commits
   and squash merges. A readable PR must be closed or merged. When an upstream exists, confirm it contains the
   branch's tip. A missing upstream leaves the content check in force. For an Orca worktree, run
   `python3 <plugin-root>/skills/orca-session-cleanup/scripts/cleanup_checks.py --worktree-id <id> --no-agent`
   without a base override and check its content, push, and PR verdicts.
2. For a worktree, confirm that `git status --porcelain` is empty and that `git status --porcelain --ignored` lists only regenerable
   caches or build output, such as `__pycache__`, `.pytest_cache`, or `node_modules`.
3. For an Orca workspace, confirm that no agent session remains and every Dispatch succeeded. Close its remaining
   shell tabs only when each shows an empty idle prompt with no running process or typed input. Keep shells marked
   for the user. Confirm that `orca ports --worktree id:<worktree id> --json` lists no listener after closing tabs.
4. For any worktree, confirm that no process has its working directory inside, for example with `lsof -d cwd -Fpn`.
   A process that detached from a terminal can still hold the working directory after the tab closes.
5. Remove a finished Orca workspace with `orca worktree rm --worktree id:<id> --json`, or a finished Git-only
   worktree with `git worktree remove <path>`. Confirm that no worktree checks out its local branch. Delete
   its ref with `git update-ref -d refs/heads/<branch> <verified-commit>` so a branch that changes after
   verification stays. After deletion, remove the corresponding local `branch.<branch>` Git configuration.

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

### Recommend cleanup for items left open

If this cleanup kept an idle shell solely for lack of ownership proof, or kept a worktree solely because a terminal
failed its close checks, run the report command below. Give it only the handles and worktree IDs encountered during
this cleanup. Repeat either selector as needed. Confirm that the worktree's branch passes the finished-work check.
Leave out worktrees with uncommitted or unpushed work, and shells with typed input or a running process.

```text
python3 <plugin-root>/skills/orca-session-cleanup/scripts/session_overview.py --recommend-cleanup \
  [--kept-shell <handle>] [--kept-worktree <worktree_id>]
```

If it returns a recommendation, end the report with that line in the user's language. The command counts a
worktree and its terminals as one item. It prints nothing for zero items. Wait for the user to request the skill.
