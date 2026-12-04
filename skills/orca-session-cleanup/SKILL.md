---
name: orca-session-cleanup
description: >-
  Show and sort Orca's Claude Code and Codex sessions by state. With approval, nudge stalled sessions, free memory
  by exiting idle sessions, remove clean finished worktrees, close leftover shell terminals, or rename tabs for their
  tasks. Use for sessions waiting on the user or stalled, after the user accepts a memory-denial suggestion, or to
  clean up leftover Orca terminals, workspaces, or the Orca board. Examples include "세션 정리해줘", "남은 터미널 정리해줘",
  "Orca 보드에 남은 워크스페이스 정리해줘", and "free memory used by my agent sessions". Plugin updates and session reloads
  use orca-plugin-refresh. Disk cleanup uses local-data-cleanup. Worktree creation and board status changes are out of scope.
compatibility: >-
  Needs Python 3.12 or later and the `orca` CLI reaching a running Orca (`ORCA_CLI_COMMAND` overrides the
  executable). `git` is needed only for clean-up checks.
---

# Orca Session Cleanup

Use this English `SKILL.md` as the only executable source.

Give the user a compact view of Orca's agent sessions, worktrees, and leftover shell terminals. Read, classify, draft,
and verify directly. Ask once about the proposed actions, then carry out the ones the user approves.

## Boundaries

- Never act on the current session (`is_current`), not even its worktree comment or unread mark, and never answer
  another session's prompt for the user.
- Never kill a process. End an agent session with its own exit command at an idle prompt. Close its terminal as part
  of worktree cleanup only after its agent exited and nothing else runs in that worktree.
- Never change a board status. Write only the comment a `sleep` needs, the tab title a
  `retitle` sets, and the display name a `set name` sets.
- One approval covers only the actions listed in the question. Silence is not approval. Anything outside the list
  needs a new question.
- A check that fails, or cannot be read, skips that session and says why. Do not retry around it.

## Workflow

### 1. Read once

```text
python3 scripts/session_overview.py
```

Run it by its path relative to the directory that holds this `SKILL.md`, once per run. It is read-only and prints
one JSON object with `host_total_mb`, `host_available_mb`, `sessions[]`, `worktrees_without_agent[]`,
`shells_without_agent[]`, `renamed_main_worktrees[]`, and `warnings[]`.
`worktrees_without_agent[]` holds every non-main worktree that no agent session runs in, with or without a terminal
(`terminal_handles` may be empty), and a main worktree only while it has a live terminal.
Exit 2 means Orca was unreachable or a required read failed; report its one-line reason and stop. Show every
warning that affects a row. A `null` memory or terminal handle means that value is unknown, never zero.

Before showing or closing leftover shell terminals, read [Leftover shell terminals](references/leftover-shells.md).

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
| `clean up` | Only `finished`, in a non-main worktree with no children (`is_main_worktree` false, `child_count` 0). Also a `worktrees_without_agent` row that is not a main worktree, has `child_count` 0, and whose work is on the remote, which the checks below decide. |
| `retitle` | The user wants tabs named, or a row's task is clear from its `display_name`, `comment`, or `prompt` while its tab shows only a path stub, a branch, or a program name. Renames the tab to `<ticket key> <short summary>`, or a short task name, judged from what the session is doing. Orca cannot report a tab title, so a title the user typed cannot be told from a default: offer it only as an individually selectable item with the proposed title shown, never preselected. |
| `keep` | Everything else, including every `working` session and the current one. |

Treat host memory as low when `host_available_mb` is under 2048 MB, the plugin's default threshold for starting
another agent session. When it is unknown, say so and do not call it low. A session with an unknown terminal handle can only be
`answer` or `keep`.

### 4. Show one table and ask once

Show one table sorted with `needs you` first, in the user's language: session, repository or display name, class,
what it waits for or did last in one line, minutes in state, memory, recommended action (for `retitle`, the
proposed title). Add the host's total and available memory, the `worktrees_without_agent` rows with their terminal
memory unknown, each with `clean up` or `keep` and the failed check, run before asking, and the warnings. Under the
table, show each `renamed_main_worktrees` row (display name, path, mode) with the recommended action `set name
<recommended_name>`: every session in a main clone shares its name, so any other name misleads them.

Then ask one question that lists the proposed actions, `sleep`, `continue` (with the exact instruction), and
`clean up`, preselected or individually selectable as the host's question tool allows, and any `retitle` and
`set name` items, individually selectable and never preselected. Wait for the answer. Run nothing before it.
When there is nothing to act on, say so and ask nothing.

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
- `clean up`: `<ref>` is the base branch of the repository, chosen as the work requires. Run it before step 4's question,
  and again for each approved candidate after its agent has exited:

  ```text
  python3 scripts/cleanup_checks.py --worktree-id <worktree_id> --base-ref <ref> [--no-agent]
  python3 scripts/cleanup_checks.py --worktree-id <worktree_id> --base-ref <ref> [--no-agent] --after-exit
  ```

  Pass `--no-agent` for a `worktrees_without_agent` row. Each prints one JSON object whose `checks` hold `pass`, `fail`,
  or `unreadable` with the value read, and `ignored`, the ignored files; it exits 0 when every check except
  `squash_possible` passes, 1 when one fails, and 3 when none fails but one is unreadable. A `fail` or `unreadable`
  check skips that session, except the squash case below; say which check and why, and do not retry around it. Judge `ignored` yourself: only
  regenerable caches pass, and copy any other ignored file, such as a handoff note, to the current session's worktree
  first. Also read the screen: it must show an idle prompt with no open question and no
  monitors, background tasks, or running subagents; for a `worktrees_without_agent` row, every terminal in
  `terminal_handles` shows an idle shell prompt with nothing running, and with none, skip the screen check and the close
  step.

  When `base_merged` is `fail` and `squash_possible` is `pass`, ask the user whether to continue and go on only on
  approval; any other `fail` keeps the worktree. After approval, exit the agent as `sleep` does and confirm the shell
  prompt (a `worktrees_without_agent` row has no agent, so send no exit command), then run the `--after-exit` call. Only
  when every check of both runs passes (or the squash case was approved), close the row's `shells` as directed in
  the leftover shell reference, or close its other listed terminals with `orca terminal close --terminal <handle> --json`. Then run
  `orca worktree rm --worktree "id:<worktree_id>" --delete-branch --json`; otherwise keep the terminal and the
  worktree and report the failed check. Never clean up a session that is not `finished`. For a
  `worktrees_without_agent` row, report the remote branch that keeps the work.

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
