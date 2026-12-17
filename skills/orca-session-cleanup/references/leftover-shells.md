# Leftover shell terminals

This skill handles leftover shells, including shells Orca marks orphaned. The orca-plugin-refresh skill handles
orphaned agent terminals.

## End and clean up a specified session

- Ask whether to end or preserve the session if unclear. For sleep or resume, follow the skill's existing workflow
  and keep the tab. Never infer an exit from a general cleanup request.
- An explicit request to terminate and clean up one session covers its agent and single-pane tab even if the
  workspace stays. Never include another session, the current terminal, worktree cleanup or branch deletion.
  Use the read-only overview. Match the named session to its `providerSession.id` and pane in
  `orca worktree ps --agent-wait --json` and record the handle, PTY and incarnation from `orca terminal list --json`.
- Require finished work and an empty idle agent prompt. Keep the session on a question, dialog, unfinished work,
  monitor, background task, subagent, draft, identity change or unreadable check. Name the reason.
- If a replacement is required, first verify it started successfully and accepted the handoff. Stop unless both
  are confirmed. Include both bracketed arguments below only for that verified handoff.

```text
python3 scripts/session_overview.py --session-tab <session_id> <handle> <pty_id> <incarnation_id> --intent end-and-clean-up [--replacement <new_session_id> --handoff-complete]
```

The command rechecks the sessions and target, sends the normal exit once, then checks for an idle shell on the
same pane before closing. Report the agent exit and tab result separately. Never retry an exit against a shell.

## Show the shells and ask once

Show the `shells_without_agent` rows in a shell table. Include the terminal handle, worktree and whether it is a main
clone, working directory, idle minutes, last screen lines, and flags for session ownership, creator exit, untouched
since worktree creation, orphaned terminal, and another agent in the worktree. Show `null` as unknown.

When offering `clean up` for a worktree, show its shells only with that worktree and include them in that action.
Show any `shells` nested under a worktree in the shell table if the worktree fails the checks for `clean up` before asking.
When a worktree cleanup is approved, use the approved IDs to close its nested `shells` through the command below.
Keep the worktree if a shell close fails or is skipped.

Include shell closure in the same approval question as the other actions. Say that closing a shell loses its screen
output. Offer each shell with a handle, PTY ID, and incarnation ID as its own action unless the worktree action
already includes it. Skip the current terminal. Preselect only rows whose `preselected` is true. A main-clone shell
and a shell beside an agent always require individual selection.

## Close approved shells

Run this command with the handle and both IDs from the approved row. Repeat `--close-shell` for each approved shell.

```text
python3 scripts/session_overview.py --close-shell <handle> <pty_id> <incarnation_id>
```

Use `--close-shell` only for approved rows. Both commands apply these checks.

- Require the same local handle, PTY, incarnation and a single pane. Exclude the current terminal and any agent.
- Require a readable current screen (`source=screen`, `limited=false`) ending in an empty prompt without a draft.
  Historical truncation does not invalidate that screen. Proving a shell was never used still requires complete,
  untruncated history.
- Require an unambiguous process mapping to that PTY and an interactive shell alone or with its macOS `login`
  parent on the same TTY. Check arguments and ancestry. Reject commands, extra processes and jobs.
- Report each failed check. Only `closed` confirms absence from a fresh, complete terminal list. A failed or
  incomplete read or a still-listed tab leaves closure `unverified`.
