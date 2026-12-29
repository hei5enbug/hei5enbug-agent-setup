---
name: orca-session-cleanup
description: >-
  Show and sort agent sessions in Orca and Herdr by state. On a cleanup request, remove verified Git and Orca worktrees, prunable
  records, and merged local branches without asking. End a specified session and close its tab on explicit
  request. Ask before other exits, nudges, standalone shell closures, or tab renames. Use for "세션 정리해줘", "남은 터미널 정리해줘",
  "Orca 보드에 남은 워크스페이스 정리해줘", "Herdr 세션 정리해줘", "clean up my Herdr sessions",
  and "free memory used by my agent sessions". Plugin updates and session reloads
  use orca-plugin-refresh. Disk cleanup uses local-data-cleanup.
compatibility: >-
  Needs Python 3.12 or later and a running Orca reached by the `orca` CLI (`ORCA_CLI_COMMAND` overrides the
  executable) or a running Herdr with `hc`. `git` is needed only for clean-up checks.
---

# Orca Session Cleanup

Use this English `SKILL.md` as the only executable source.

Give the user a compact view of agent sessions, worktrees, local branches, and leftover terminals. Carry out verified
cleanup within the requested scope, then ask once about uncertain cleanup and other proposed actions.

## Boundaries

- Never act on the current session (`is_current`), not even its worktree comment or unread mark, and never answer
  another session's prompt for the user.
- Never kill a process. Use the agent's exit command at an empty idle prompt. For worktree cleanup, close its
  terminal only after the agent exits and nothing else runs in that worktree.
- Never change a board status. Write only the comment a `sleep` needs, the tab title a
  `retitle` sets, and the display name a `set name` sets.
- One approval covers only the actions the user selects. Silence is not approval. Never delete a remote branch.

## Workflow

### 1. Read once

```text
python3 scripts/session_overview.py
python3 scripts/session_overview.py --cleanup-safe [--repo <repository path>] [--target <worktree path or branch>]
```

Run one command by its path relative to this file. The first command is read-only. Use `--cleanup-safe` when the user
asks to clean up worktrees or local branches. Repeat `--repo` for the requested repositories. Omit it when the request
covers all registered local repositories. For a narrower request, pass one `--target` per absolute worktree path or
branch. A branch target requires `--repo`. Honor requests to show results first or limit the work to terminals or sessions.

The overview includes sessions, agent-free worktrees, shells, main-clone names, host memory, and warnings. It also
lists `git_worktrees[]`, `prunable_worktrees[]`, and `local_branches[]` for Git-only worktrees, missing worktree records,
and unchecked-out local branches. `--cleanup-safe` adds `cleanup[]` with the result and the checks for each item.
Exit 2 means that no app and no named repository could be read; report its one-line reason and stop. Show every
warning that affects a row. A `null` memory or terminal handle means that value is unknown, never zero.

Before using a row whose `app` is `herdr`, `herdr_finished`, `herdr_sleeping`, or an app with `read: false` in `apps`, read
[Herdr sessions](references/herdr.md).
Before handling a specified session exit or leftover shells, read [Leftover shell terminals](references/leftover-shells.md).
Before reporting or offering removal of a worktree kept for uncommitted or unmerged changes, read
[Retained changes](references/retained-changes.md).

### 2. Classify

Judge each session from `last_assistant_message`, `state`, `board_status`, `comment`, `prompt`, and
`minutes_in_state`; the last message ends with what the session asks.

| Class | Meaning |
|---|---|
| `needs you` | It asks the user a question, decision, or approval. |
| `working` | `state` is `working`. |
| `stalled` | Its turn ended, the work is not finished, and nothing is asked of the user. |
| `finished` | Its work is done and nothing is left. |
| current | `is_current`; shown, never acted on. |

A `done` session with no clear ending is `stalled`, not `finished`. When the message cannot decide it, say
so in the row instead of guessing.

### 3. Recommend one action per session

| Action | Use when |
|---|---|
| `answer` | `needs you`. User only: show the question in one line. |
| `continue` | `stalled`. Send one instruction. Draft it only when the next step follows from that session's own last message; otherwise ask the user for it. |
| `sleep` | It waits on something slow, such as a review, a schedule, or the user, and host memory is low or it has waited long. Exits the agent CLI, keeps the terminal. Never for a session that would lose work by exiting: one whose screen shows monitors, background tasks or terminals, or running subagents, or whose last message says it will continue by itself at a later time, unless you found the process or scheduler that does that outside the session. |
| `end and clean up` | Explicit request for one finished session. Verify any handoff, exit the agent, close only its verified tab and confirm absence. Keep the workspace and branch, including in a main clone. Follow the reference directly, skipping the approval question. Preserve sleep or resume tabs. Ask first if intent is unclear. |
| `clean up` | Only `finished`, in a non-main worktree with no children (`is_main_worktree` false, `child_count` 0). Use `cleanup[]` for worktrees without an agent and for Git-only items. |
| `retitle` | The user wants tabs named, or a row's task is clear from its `display_name`, `comment`, or `prompt` while its tab shows only a path stub, a branch, or a program name. Renames the tab to `<ticket key> <short summary>`, or a short task name, judged from what the session is doing. Orca cannot report a tab title, so a title the user typed cannot be told from a default: offer it only as an individually selectable item with the proposed title shown, never preselected. |
| `keep` | Everything else, including every `working` session and the current one. |

Treat host memory as low when `host_available_mb` is under 2048 MB, the plugin's default threshold for starting
another agent session. When it is unknown, say so and do not call it low. A session with an unknown terminal handle can only be
`answer` or `keep`.

### 4. Show one table and ask once

Show one table sorted with `needs you` first, in the user's language: session, repository or display name, class,
what it waits for or did last in one line, minutes in state, memory, recommended action (for `retitle`, the
proposed title). Add host memory and warnings. For each cleanup row, name the item and its result. `removed` is complete.
`keep` stays without a question. Offer `ask` with the failed or unreadable check. Report `content` and `pushed` separately
where present. Omit an already removed worktree's shells from the proposed actions. Under the table, show each
`renamed_main_worktrees` row (display name, path, mode) with the recommended action `set name
<recommended_name>`: every session in a main clone shares its name, so any other name misleads them.

Then ask one question that lists the proposed actions, `sleep`, `continue` (with the exact instruction), and
`clean up` for finished sessions. Offer uncertain cleanup, `retitle`, and `set name` individually without preselection.
Wait for the answer before acting on these items. Ask nothing when no action requires approval.

### 5. Run the approved actions

- `continue` queues the instruction. Before sending it, read [Messaging another session](../../instructions/cross-repository.md#messaging-another-session).
- `sleep` reads `orca terminal read --terminal <handle> --screen` just before typing the exit command for its
  `agent_type`. Send with `orca terminal send` only at an idle prompt with no open dialog or typed input.
  Wait until the screen shows the shell prompt, and read the
  resume command it printed, such as `claude --resume <id>` or `codex resume <id>`. Then run
  `orca worktree set --worktree "id:<worktree_id>" --comment "<one-line sleep note with the resume command> · <previous comment>" --json`,
  leaving the board status alone. If no resume command shows, say so and keep the session's `conversation_name`
  in the note.
- `retitle`: `orca terminal rename --terminal <handle> --title "<title>" --json`. It types nothing into the
  terminal, so it needs no screen check.
- `set name`: `orca worktree set --worktree "id:<worktree_id>" --display-name "<recommended_name>" --json`. Then read
  the worktree back with `orca worktree list --json` and report it set only when its entry shows that `displayName`
  (for an empty one, `displayNameMode: automatic`); otherwise report what it shows. Never run it without the user's
  approval in that question.
- Uncertain cleanup: run the command below with the four values from each approved row's `selector`. Repeat the flag
  for multiple approvals. A newly failed safety check keeps the item. Copy approved non-regenerable ignored files to
  the current worktree and clear the originals only with approval before rechecking. Report what the command returns.

  ```text
  python3 scripts/session_overview.py --cleanup-approved <kind> <repo> <target> <head>
  ```

- Finished agent `clean up`: run the check before step 4's question, then again after the approved agent exits.

  ```text
  python3 scripts/cleanup_checks.py --worktree-id <worktree_id>
  python3 scripts/cleanup_checks.py --worktree-id <worktree_id> --after-exit
  ```

  Keep the session on any `fail` or `unreadable` and say which check kept it. `pushed: not_applicable` is allowed.
  Judge `ignored` yourself. Only regenerable caches pass. Read the screen and confirm an idle prompt with no question,
  monitor, background task, or running subagent. After approval, exit the agent as `sleep` does and confirm the shell
  prompt. When both runs pass, close the terminal and run
  `orca worktree rm --worktree "id:<worktree_id>" --delete-branch --json`.

Exit commands:

| Agent | Command |
|---|---|
| Claude Code | `/exit` (alias `/quit`) |
| Codex | `/quit` (`/exit` is the same) |

### 6. Report

For each action, report its result. Report the host's available memory before and after, rerunning only
`orca diagnostics memory --json` for the after value, and list the user-only items that remain.

To wake a slept session later, on request, read that terminal's screen and send its recorded resume command only
when it shows an empty shell prompt.
