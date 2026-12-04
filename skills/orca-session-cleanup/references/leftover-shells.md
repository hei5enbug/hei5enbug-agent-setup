# Leftover shell terminals

This skill handles leftover shells, including shells Orca marks orphaned. The orca-plugin-refresh skill handles
orphaned agent terminals.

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

The command closes only a local shell with the same handle, PTY, and incarnation, a complete screen showing an
empty prompt, and an available process mapping that confirms only its shell is attached. It excludes the current
terminal and terminals running an agent. Report each result, including the failed check on a skip. Run the command
only after the user approves the listed rows.
