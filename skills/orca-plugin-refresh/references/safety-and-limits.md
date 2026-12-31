# Why the script skips, defers, or fails a session

## Safety and limits

- Commands are argument lists, never a shell. Each host updates a marketplace at most once per run, then the
  plugin: Claude Code runs `claude plugin marketplace update` and `claude plugin update`, and Codex runs
  `codex plugin marketplace upgrade` and `codex plugin add`. `update` and `apply-installed` also run `claude update`
  once first.
- Before reporting an install as successful, the script checks the installed manifest name and version and every
  hook target that points into the plugin directory. For this plugin it also checks every required hook target,
  the Claude Code mod files, and the instruction digest. A failed plugin does not hide another plugin's or host's
  successful result.
- The Codex gate reads the Codex rollout files modified in the last 30 minutes and those a live Codex process holds open,
  and counts a session as idle when the newest turn boundary in the bounded tail is `task_complete` or `turn_aborted`.
  A newer `task_started` means the turn is busy. Events after the boundary leave that state in effect. The gate defers
  when it finds no boundary or the last line is partial or unreadable. An unreadable process list keeps every rollout
  whose turn has not ended, whatever its age, and defers the gate. It
  reads no prompt text; to judge staleness it reads only the times of the origin session's prompt records. It names every
  busy rollout, each matched to an Orca terminal through the Codex session markers' transcript path or reported as
  `outside_orca`, with its origin or `origin_unknown`. The script waits for a non-interactive run that is not stale
  without a question, and asks one `codex_install` question per other busy session, once per run. It presses Esc in a
  Codex session only after an `interrupt` or `end` answer, once, after every `wait` session is idle, and types nothing else
  into a busy Codex session.
- An `end` answer ends an Orca Codex session with one Esc, a confirmed turn abort within 15 seconds, `/exit`, and a confirmed
  process end, and never resumes it or sends it a continue prompt. For a run no marker names it sends a termination signal
  to that run's one process only, after checking again, right before the signal, that the process still holds that rollout
  with the recorded start time; an ambiguous or changed match gets no signal and no `end` option. The session running the
  skill never gets `end`. Any step not confirmed stops the sequence with nothing more sent, and the install treats the
  session as `wait`.
- A busy Claude Code or Codex session other than the one running the skill whose last prompt is more than 24 hours old
  is asked before anything is sent to it, queued commands excepted, once per run; `references/busy-sessions.md` holds
  the question and its options. Its `end` answer sends one Esc, waits up to 15 seconds for the turn to stop, sends
  `/exit`, and waits for the process to end within the resume's exit limit, never resumes it, and sends it no continue
  prompt. A step not confirmed stops the sequence with nothing more sent: `failed` with `interrupt_unconfirmed`, or with
  `exit_timeout` when only the process end is not confirmed. The Esc declines an open permission prompt, and ending a
  session stops its background work.
- A command goes only to a connected, writable terminal whose input line is empty or was cleared as below, and that
  is idle or is a Claude Code session in a turn in progress other than the one running the skill. For such a busy
  session the script types `/reload-plugins`, and `/compact` when stale, as queued commands after the same input
  checks, a draft recheck, and a recheck that the turn is still running, types held text back at once, and sends
  nothing more to it while a queued command has not run and its turn is busy. It types nothing, deletes nothing, and
  asks the user (`awaiting_answer`) when a dialog is open, the input cannot be restored exactly, a plugin changed in
  this run may need `--force`, orchestration mail is pending, or the turn record or input line cannot be read. No
  answer authorizes `--force`; `references/busy-sessions.md` holds the reasons and options.
  The host's own turn record decides idle or busy first and is read again right before each send, where an
  undecided record needs `tui-idle` too; a Claude Code transcript whose newest turn has ended with no background
  task, subagent, or scheduled wakeup owing a notification, also anywhere earlier in the file, or that ends with a
  finished slash command and either nothing active before it or, when the file is unchanged for 300 seconds, an
  earlier turn with no end record, means idle, even when no record follows the handoff, except that a turn ended
  with only a background task, subagent, or wakeup owing a notification means idle only for the session's next action
  when that is `/reload-plugins`, which keeps the process and its tasks, and `/compact` or `/clear` remaining after it
  waits. A one-time `CronCreate` schedule owes nothing once its first matching minute has passed; a recurring or unreadable
  one always does. When the next action is `/compact` or `/clear`, or the step is `resume`, which ends the tasks, the session is
  not ready (`background_task`), and Orca's `tui-idle` never overrides that; it is sent once a turn ends with nothing
  owed. A session still waiting for that reason at the six-hour deadline ends as `not_idle_before_deadline`. A turn
  in progress means busy. A Codex rollout uses the same turn boundaries as the install gate. When the record is missing,
  partial, or not decisive, Orca's `tui-idle` decides. A short race remains.
- Orca delivers an orchestration mail notice by typing it into an idle agent's input line and pressing Enter,
  which submits whatever is already on the line. Before it probes, sends, or types held input back, the script
  reads Orca's orchestration inbox and leaves a session alone if Orca still needs to type or submit a notice for
  unread mail, or if the inbox cannot be checked. A notice Orca has already typed and submitted no longer holds
  the session. Held input is typed back after two minutes even then, so it is not lost. Mail that arrives during
  the probe or the send itself remains a race.
- Read the Claude Code draft with `orca terminal read --screen --json` and compare it with the input record.
  Use the record only for the marker's conversation and when it was written after the session's process started.
  A matching typed hash, a paste or image placeholder, or a newline means typed input. A blank draft and an empty
  input record agree that the line is empty. The record stores hashes and a length. A nonblank draft that matches
  a recorded suggestion is ambiguous because a failed record update can leave that same suggestion hash on disk.
- Use the probe when a nonblank draft stays ambiguous across reads five seconds apart.
  Type one `x` and send one backspace only when it exactly replaced a suggestion or was inserted at
  the cursor. Confirm the original draft. When Orca omits `draft`, treat it as empty only when the screen shows an
  empty Claude Code input line. If the read fails, keep polling without typing.
- When the session's composer record states `stash_possible: false`, the script sets typed input aside with Ctrl+S
  instead, including several lines and paste or image placeholders, and sends the command once the line reads empty.
  Claude Code gives stashed input back on the next submit, which the command is, so the script types nothing back. It
  reports `restored` once the line shows the input again, or `failed` with `input_stash_restore_unconfirmed` and the
  note `press_ctrl_s_on_empty_input_to_restore` after two minutes. Claude Code keeps one stash, so a record that
  cannot rule out a stash of the user's, or a Ctrl+S that changes nothing, leaves the paths below in effect.
- When the verdict is typed text of one line without a paste or image placeholder or a leading `-`, the script
  holds it in memory, clears it with backspaces, and sends the commands.
  It types the draft back without Enter after the last action is confirmed or fails, or before deferring the
  session. If a failed clear leaves part of the draft, the script completes the line.
  If the foreground still cannot read the line two minutes after restoration starts, it saves the draft in a
  private run-state file and reports `deferred` with `input_restore_pending`. The helper keeps trying until the
  later of the entry deadline and two minutes after restoration starts. The script removes the file after
  restoration ends if the helper could read the file. A crash while the draft is held only in memory can lose it.
  The script discards input it cannot restore exactly before refresh and reports it as `cleared`.
  The script checks the draft again just before each send.
- After an interrupted probe, read the draft at each check. Keep a pending probe across the handoff and any later
  `apply` using draft digests. Wait without typing another probe while the first might still be on the line.
  - When the line holds just the pending `x`, send one backspace and confirm an empty line or the suggestion.
  - When the `x` may be mixed with other text, leave the line alone. Resume the usual checks once a read confirms
    the original draft or a line without the probe character.
  - At the six-hour deadline, report `failed` and the terminal handle. Use `probe_character_left` with the 1-based
    `probe_position` when known, `probe_interrupted_check_input` when the probe is unresolved, or
    `input_line_unreadable` when the draft read could not be judged. Repeated interrupted probes that left a clean
    line end `skipped` with `probe_kept_interrupted`.
- `ended_by_user` (`skipped`) means the user answered `end`: the session was ended and not resumed.
- `/clear` runs only after Claude Code refuses to compact and the transcript, read again right before the send,
  holds no prompt.
- Each result is confirmed from transcript records appended after the send, or from a marker rewritten after it,
  and from the screen only when no transcript is available.
- One machine-wide lock covers each terminal write, a key or a command, and nothing else. No process holds it while it
  waits, so `apply`, `decide`, and `refresh` run while the helper confirms commands. A process that needs it waits up
  to 30 seconds, then returns `already_running`.
- A process claims a session from its first key until the results are confirmed or given up, and types nothing into a
  session another running process has claimed. A session claimed by a process of the same run is left to that run's
  helper; a session claimed by another run's process is deferred to the run's own helper, which types only after the
  claim ends. A claim whose process is gone does not count. Closing a terminal is refused like typing, and a saved
  answer for a claimed session stays pending until the claim ends or the helper's limit passes.
- The Codex marketplace update and installs run under a separate install lock, so two install jobs never overlap and an
  install never blocks session typing.
- Each run starts at most one helper. Deferred sessions, this session, and a pending Codex install job each have six
  hours from handoff. Sessions a later `apply` defers join the running helper. The helper ends its Orca waits before
  exiting. A queued command still unconfirmed at the deadline ends `queued_unconfirmed`.
- When the Orca idle wait fails for a session, the helper checks that session by polling until its deadline.
- `/compact` summarizes the conversation, so it runs only for sessions whose instructions are stale.
- A Codex session that was compacted loads the new instructions at its next turn; the report says so.
- Only Orca-managed terminals are reached. Codex sessions and runs outside Orca still count in the install gate when they
  wrote a rollout file in the last 30 minutes or a live process holds it open, and follow the same rules; they never get
  `interrupt`.
- Manual updates outside this workflow and another process deleting a loaded plugin directory remain outside
  this skill's enforcement boundary.
- Run state lives under `~/.local/state/hei5enbug-agent-setup/orca-plugin-refresh/`, or under
  `$XDG_STATE_HOME` when it is set, and markers live under Orca's user-data directory. Neither stores prompts
  or transcripts.
