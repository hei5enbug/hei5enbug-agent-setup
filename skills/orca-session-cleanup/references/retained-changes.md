# Retained changes

Read this when a cleanup request covers a worktree that a check kept only because it holds uncommitted changes or
commits that are not in the fetched base. A retained worktree is not an active one: report the check that kept it.

## Diagnose

Skip, and report as kept, the current worktree, a main clone, a worktree with child worktrees, one where an agent
session, a running process, a listener, or typed shell input remains, one with a terminal kept for the user, and one
whose required check is unreadable. For each other item, run, by its path relative to the `SKILL.md`:

```text
python3 scripts/worktree_backup.py diagnose --path <worktree path> --base <fetched base ref>
```

Use the fetched base the cleanup check used, such as `origin/main`. The command only reads. Report its verdict per
item: `represented` means every staged, unstaged, untracked, and commit change is already in the base; `unique` means
some work exists only here; `unreadable` means a required read failed, and the item stays without a choice.

## Ask once

Add one choice to the question of step 4 that covers the `represented` and `unique` items: back up and remove them.
Name each item and its verdict, the backup folder `<state>/hei5enbug-agent-setup/worktree-backups/<repository
folder>/`, where `<state>` is `XDG_STATE_HOME` or `~/.local/state`, and that the backups stay until the user deletes
them. Keep every file and commit until the user selects the choice.

## Back up, verify, and remove

For each approved item, in order:

1. `python3 scripts/worktree_backup.py backup --path <worktree path> --dest <backup folder>` and read `backup`.
2. `python3 scripts/worktree_backup.py verify --path <worktree path> --backup <that folder>`. On anything but
   `{"ok": true}`, keep the worktree and report the failures.
3. Recheck that no agent session, process, listener, or typed shell input remains, as the finished-work checks do.
4. Run `verify` once more, then remove: `orca worktree rm --worktree "id:<worktree_id>" --force --json` for an Orca
   workspace, or `git worktree remove --force <worktree path>` for a Git-only worktree. Keep the local branch; never
   delete a remote branch.

Report each removed item with its backup folder, and each kept item with its reason.
