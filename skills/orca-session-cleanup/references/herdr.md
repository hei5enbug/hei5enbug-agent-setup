# Herdr sessions

Read this before classifying or acting on a row whose `app` is `herdr`, or offering anything from `herdr_finished` or
`herdr_sleeping`. The workflow, the one table, and the one question of [the skill](../SKILL.md) stay the same.

- **Reading.** The overview reads the Herdr core that already runs and never starts one. In the table add a column that names
  the app of each row. When `apps` shows an app with `read: false`, name it and its `reason` above the table and go on with the
  other. `running: false` needs no mention. With Orca unread, worktree rows come only from the named repositories or those of
  the Herdr sessions. A row whose check `not_in_orca` is unreadable is an `ask`: say that Orca may manage that worktree.
- **Class.** Use the row's `class` when it is set. When it is `null`, judge from `last_assistant_message` with the rules of
  step 2. `message_source: screen` means the text is the end of the screen, not a message.
- **Actions.** Offer only an action in the row's `actions`, by the conditions of step 3. An empty list means the current
  session or a helper of a working session. Show a row with `helper_of` directly under the row of that terminal. With
  `answer`, show the question and send nothing.
- **Finished terminals.** Show them as one row with their number. When there is at least one, add one item to the question:
  removing all of them, and that their output is deleted with them. Never remove one without that approval.

Run each approved action by its command. `<created_ms>` is the row's value, so that no other terminal with the same address is
touched. Repeat the flag for several terminals of one action.

| Action | Command |
|---|---|
| `continue` | Read "Sending a message" in [Herdr sessions](../../../instructions/herdr-sessions.md#sending-a-message), then send the approved text with that script. |
| `sleep` | `python3 scripts/herdr_sessions.py --sleep <terminal> <created_ms>` ends the agent and stores its conversation ID in the terminal's `sleep` label. |
| `end and clean up` | `python3 scripts/herdr_sessions.py --end <terminal> <created_ms>` ends the agent and closes its terminal. The worktree and branch stay. |
| `clean up` | Run `--end` as above. When it reports `ended`, run `session_overview.py --cleanup-safe --repo <repo_path> --target <path>`, which removes the worktree only when every check passes, and repeat it with the branch as the target. |
| `retitle` | `herdr-app do tab.rename --id <tab_id> --name "<title>"` |
| Finished terminals | `python3 scripts/herdr_sessions.py --remove-finished <address> <created_ms>` for each one in `herdr_finished.terminals` |

The script reads the terminal again before it acts. `kept` means nothing was done, and `unverified` means that the result is not
confirmed: report either with its `reason`, and never repeat an exit command against a shell.

To wake a slept session on request, give the user its `resume_command` from `herdr_sleeping` and the terminal to run it in. Do not
send it: what an agent's terminal sends arrives there as a tagged message, not as a command.
