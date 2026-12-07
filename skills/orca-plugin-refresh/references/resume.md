# Resume a session

`apply` automatically resumes each other session with `host_release_outdated` or `codex_plugin_folder_replaced`
that passes every check below. A resumed session gets no `/reload-plugins`,
because the new process loads the installed plugins at start, and it gets `/compact` afterwards only when its loaded
instructions are stale, so the conversation ends with one copy of the current instructions. A session that fails a
check stays as planned, shows the failed check in `resume_check`, and is offered once for approval. A session with
`plugin_load_error` is never resumed without approval. A busy Codex session is `deferred` with the remaining action
`resume`, which the helper carries out without asking once its rollout records the end of the turn; a check that fails
then, when it still fails at the six-hour limit, ends it `skipped` with `resume_check` and `resume_approval_needed`.

Run the `resume` subcommand only for a Claude Code or Codex session that reports `resume_approval_needed`, and only for the
terminals the user approved in the current request. Run `python3 <script> resume --run-id <run_id> --terminal <handle> --json`, repeating
`--terminal` once per approved session. The handle is the full Orca terminal handle, not the `…` suffix in a report.

## Codex

- Read the thread ID from the rollout's `session_meta` record. Keep the process's `CODEX_HOME` and launch options.
  Drop the old prompt, resume selector, `--last`, and `--all`. An unknown option or unreadable help stops the
  resume before `/exit`.
- Apply the idle, empty-input, and process-exit checks below. In the same terminal, launch
  `codex resume <thread ID> -c check_for_update_on_startup=false`, replacing any existing override for that key.
- Confirm a new Codex process in the same terminal with the same thread ID and `CODEX_HOME`, and check that the
  screen shows the Codex input line. Report `done` with `resumed` and `instructions_load_on_next_turn`.
  Observed Codex resumes reached the input line while the old marker remained. A fresh Codex session wrote its
  marker on its first turn.
  The helper accepts the marker when the next turn writes it and leaves a confirmed resume complete.
- If the screen shows the Codex CLI update prompt with **Update now** and **Skip**, report `codex_update_prompt`
  and send no key.
- After `decide` installs the Codex update, apply these checks to Codex sessions on older CLI releases or replaced
  plugin folders.

## Claude Code

For each named Claude Code terminal, in this order, it:

1. Reads the conversation ID from the session marker's transcript file name. Without one it skips the session.
2. Checks that the session is idle by its own turn record, owes no background notification, has no open question or
   approval prompt on screen, and has an empty input line. It reads the same input record and screen as refresh, with the fallback probe and
   cleanup in [Safety and limits](safety-and-limits.md).
3. Finds the session's process by the `ORCA_TERMINAL_HANDLE` in its own environment, and reads its exact arguments and
   `CLAUDE_CONFIG_DIR` from that process, never from the terminal's shell.
4. Sends `/exit`, waits up to 60 seconds for that process to end, then keeps checking for 120 more seconds. It sends
   one line in the same terminal once the process is gone and the terminal shows a shell prompt with an empty input
   line, and the line is: the process's
   `CLAUDE_CONFIG_DIR`, the current `claude` executable, the original option arguments, and
   `--resume <conversation ID>`.
   A prompt counts as empty when it ends with an ASCII prompt character, or, for a line with no ASCII prompt
   character, with a private-use glyph such as a Powerline separator and no wide right-side gap.
   It reads which tokens are option values from `claude --help`, drops the positional prompt, and drops `--continue`,
   `--resume`, `--session-id`, `--fork-session`, and `--print`. When the help is unreadable or an option is not in it,
   it skips the session before `/exit` as `launch_arguments_unknown`.
5. Confirms that the session marker was rewritten with `source: resume` for the same conversation, that the new process
   has the same `CLAUDE_CONFIG_DIR`, and that a following `/reload-plugins` loads without an error. The resume in `apply` sends no reload and skips
   that last confirmation.

## Report each session

- `done` with `resumed`: every confirmation passed. `note: no_config_dir_in_process` means the ended Claude Code
  process had no `CLAUDE_CONFIG_DIR` to include. `release_before` and `release_after` name the two releases when known.
- `skipped`: nothing was sent and the session was not ended. `busy`, `unsent_input`, `input_unknown`, and the other
  not-ready reasons mean it was not idle with an empty input line. `background_task` means a background task, subagent,
  or wakeup still owes a notification, and ending the session would stop it; tell the user and let them choose again
  later. `session_id_unknown`, `process_not_found`, `session_process_ambiguous`, `claude_missing`, and
  `launch_arguments_unknown`, and `codex_missing` mean the script could not identify what to resume.
  `not_an_agent_session` means the terminal is neither a Claude Code nor a Codex session. `resume_not_needed` means
  the Codex session no longer needs a resume.
- `done` with `exit_late`: the process ended, or the terminal showed an empty shell prompt, only after the first 60
  seconds, and the resume line was sent after that.
- `failed`: the session was ended. `exit_timeout` means no resume line was sent, and the report carries
  `terminal_handle`, the exact `resume_line`, and `exit_state`: `ended_late` (the process ended but the terminal showed
  no empty shell prompt), `process_list_unreadable` (the process list could not be read), or `still_running`.
  `ended_late` also carries `prompt_shape`: the last screen line's final character, whether it is non-ASCII, whether it
  has a shell prompt character, and whether an agent screen is still shown, so the cause can be told without reading the
  terminal. Give the user the terminal and the exact line. Tell them to run it only after confirming that the old process
  ended and the terminal shows an empty shell prompt.
  `resume_marker_missing` means Claude Code did not write a new marker. `resume_session_mismatch` means the resumed
  conversation does not match. `resume_input_unconfirmed` means the Codex input line could not be verified.
  `resumed_process_missing` and `config_dir_mismatch` mean the new process is missing or runs on a
  different configuration folder. `plugin_load_error` means the resumed session still reports a load error, with
  `plugin_load` holding the counts. Tell the user to check that terminal; the script never retries.

## Memory pressure sweep

- A main-session prompt starts at most one detached sweep when macOS memory pressure reaches warning or higher.
  `memory_resume=off` disables it. An unset or invalid value uses `log`.
- Check other Claude Code sessions in Orca, largest process tree first. Stop when pressure returns to normal.
  Require 60 minutes of idle time, an empty input verdict from the record, an idle turn with no work owing,
  a readable inbox with no unread delivery due, reproducible launch arguments, and a session the sweep can claim.
  Skip on unresolved MCP state, changed runtime options, open tasks, unconfirmed approvals or permission mode,
  a plugin load error, or any missing evidence. The eligibility checks send no keys.
  Keep the task-list check until resume with open tasks has been verified.
- In `log` mode, append a JSON line per checked candidate to `memory-resume.jsonl` in the plugin state folder.
  Each row records the time, terminal, process-tree and identified MCP footprints, idle minutes, verdict, reason,
  and resume line with configuration arguments redacted. Match child processes against inline and file-based MCP
  launch configurations. Report `mcp_attribution: unknown` when a child might belong to an unresolved configuration.
  `on` also logs with `mail_hold_unavailable` until mail delivery can be held through the restart.
- If a restart under a mail hold fails, keep mail held and stop the sweep. Close the target terminal only after
  confirming it contains an empty shell and no agent process. Report `shell_safety_unconfirmed` in the failure
  reason when the shell could not be secured.
