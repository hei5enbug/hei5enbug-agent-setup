# Busy Claude Code sessions

## Queue path and questions

Claude Code queues a command typed during a turn and runs it after the turn ends, one at a time. So `apply` does not
wait for a busy Claude Code session other than the one running the skill. After the usual input checks, the draft
recheck, and a recheck that the turn is still running, it types `/reload-plugins`, and `/compact` when the session's
instructions are stale, into the input line at once and types any held text back before it returns. The session is
`deferred` with the detail `commands_queued` and the `queued` list. This session itself keeps `queued_after_turn`.

A busy session whose turn did not come within the foreground time goes to the helper, which queues its commands the same
way on its next pass, without waiting for the session to be idle. While a dialog is open or another check refuses, the
helper types nothing, asks nothing, and tries again on each pass. It never deletes input it could not type back that it
saw during the turn; it waits until the line is empty or restorable, and at the six-hour limit ends the session
`skipped` with `input_not_restorable`.

The helper confirms each queued command from transcript records after the queue offset, or a compaction from a marker
rewritten after the queue time, and sends nothing more while a queued command has not run and the turn is busy. It
goes back to the ordinary deferred path only after the turn ended and the reload or compact timeout passed without
evidence, rechecking what is still needed, so each command is sent once. Before each queued command after the first, the
turn, the screen, and the input line are checked again; an ended turn, a dialog, or new input stops the typing, and the
commands not typed wait for the ordinary path after the turn. A session still waiting for its answer, or answered `skip`, is left alone by a later
`apply` of the same run. A reload that Claude Code answers with
the MCP-tools refusal is `failed` with `reload_needs_force`. At the six-hour limit an unconfirmed entry is `skipped`
with `queued_unconfirmed`; the commands may still run.

The queue path uses the same screen read and pending probe cleanup described in [Safety and limits](safety-and-limits.md).
When the read fails or has no draft, keep polling without typing or queueing commands.

In five cases the script types nothing and deletes nothing. The session becomes `awaiting_answer` and `questions`
holds one question for it: `id`, terminal, host, worktree, title, `reason`, `background`, and `options`. `background`
is `true` when a background task, subagent, monitor, or wakeup may still report back, `false` when none does, and
`null` when the transcript cannot tell, which counts as `true`. `apply`, `refresh`, and `status` list the questions,
and `awaiting_answer` counts as ok for the exit code.

| `reason` | Why the script asks |
|---|---|
| `dialog_open` | A permission prompt or another dialog is open, so typing would answer it. |
| `input_not_restorable` | The input line holds text the script cannot type back exactly, such as a paste placeholder. |
| `reload_needs_force` | A plugin this run changed for the session declares MCP servers (a `.mcp.json` at its root or an `mcpServers` key in its `.claude-plugin/plugin.json`) in its loaded or installed folder, or a folder or the session marker cannot be read. A plugin changed outside this run is not predicted; its refusal stays `failed` with `reload_needs_force`. |
| `orchestration_mail_pending` | Orca still needs to type or submit a notice to the session for unread orchestration mail, or its inbox cannot be checked. See [Safety and limits](safety-and-limits.md). |
| `state_unreadable` | The turn record or the input line on the rendered screen cannot be judged. |

## Options

Each question offers three options with an English `effect` sentence built by the script, and a stale session also gets
`end` (see "Stale busy sessions"). Ask every unanswered question in `questions` (one without an `answer`; `decide` and
`status` also list answered ones) as soon as the script returns, before any other report, with the question tool and
the options the question carries (up to four questions per call), then run `decide`.

| Option | Effect |
|---|---|
| `wait` | Nothing is typed now. The helper sends the commands once the session is idle, with the usual checks. When the line holds text the script cannot type back exactly, whatever the `reason`, it sends nothing and deletes nothing while that text is on the line; when the line becomes empty or restorable while the turn is still running, it types the commands as a queued command at once, and it ends the session `skipped` with `input_not_restorable` when the line does not change within six hours. |
| `interrupt` | Described under the interrupt rules. For `dialog_open`, the Esc declines the open prompt, and the effect sentence says so. |
| `skip` | Nothing is sent. The session ends `skipped` with `skipped_by_user`. |

No answer authorizes `--force`. A session with no answer stays `awaiting_answer` and nothing is sent to it.

## The decide command

Run `python3 <script> decide --run-id <run_id> --answer <question id>=<wait|interrupt|end|keep|skip> [--answer ...] --json`
with a shell timeout of at least 600 seconds, once for all answers. It records `wait` and `skip` answers first, under the run-state lock only and without the machine-wide
typing lock, and returns at once when no other answer remains. An answer for a session another process has claimed or
the helper holds types nothing: it is saved for the helper, which applies it once, so an `interrupt` is one Esc and,
after the actions are confirmed, one continue prompt. The helper checks the saved question's conversation and the 15-second
turn stop exactly as `decide` does, and keeps an `end` pending while another process holds the claim. It returns the sessions it handled. Each answer is saved right after its session is handled, so a rerun after a partial failure does not
repeat an action. An unknown question id, or an answer that differs from the one already saved, returns `question_unknown`
and does nothing; an answer that repeats the saved choice is ignored. A question records the conversation it was asked
about: when the terminal runs another conversation by the time of an `interrupt` answer, nothing is sent and the session
is `failed` with `session_replaced`.

## Stale busy sessions

A busy Claude Code or Codex session other than the one running the skill is stale when its last prompt is more than 24
hours old. The prompt and the fallback to the start of the session's process are the ones under "Codex sessions"; a
record a subagent writes is not a prompt, so a subagent belongs to its session and gets no question of its own. The
session running the skill is never asked, because ending it would stop the run that carries out the answers. `apply`
checks this before it resumes, sends, or queues anything. The helper checks it on every pass for each session it still
waits for or resumes, so a session that becomes stale while deferred is asked then: its question is saved in the run
state, `status` returns it, and `decide` answers it. Each session is asked at most once per run, and the answer applies
to the install question too.

| Busy and stale session | Result |
|---|---|
| A Claude Code session that can take queued commands | The commands are queued at once as above, and the refresh never waits for the answer. A second question, reason `stale_session`, offers `end` and `keep`. |
| A Claude Code session the foreground did not reach in time | The helper queues its commands as above, without a question. |
| A session whose commands are not queued because of one of the five reasons | One question that keeps its reason and adds `end`. |
| Any other session whose commands are not queued: a Codex session the Codex install holds back, or a Claude Code session another process claimed | One `stale_session` question with `wait`, `interrupt`, `end`, and `skip`. A Codex session on a replaced plugin folder is not marked for resume while the question is open. |
| A Codex session the Codex install does not hold back, such as one on another profile | Refreshed as any busy session is, after its turn. A second question, reason `stale_session`, offers `end` and `keep`. |

The question shows `stale` and `last_prompt` (its time, the age in hours, and its basis: `last_prompt` or
`origin_process_start`). Nothing is typed before the answer, except the queued commands of the first row.

| Answer | Effect |
|---|---|
| `keep` | Nothing changes; the queued commands stay. |
| `wait`, `interrupt`, `skip` | As for the five reasons. A Codex session on a replaced plugin folder answered `wait` stays deferred with the action `resume`, which the helper carries out once its turn ends. |
| `end` | Offered only while the terminal's one agent process was found. It must still be that process, with its start time, when the answer is carried out. One Esc, a turn stop confirmed within 15 seconds (a Codex session: a recorded turn abort only), then `/exit` once the input line is empty, and a process end confirmed within the resume's exit limit; a session whose commands are queued gets 120 more seconds for a late exit before `exit_timeout`, because its queued commands run first. The session is never resumed and gets no continue prompt. |

| `end` result | Status |
|---|---|
| The turn stopped and the process ended | `skipped` with `ended_by_user` |
| The turn did not stop within 15 seconds, or a Codex rollout recorded no turn abort or was lost; only the Esc was sent | `failed` with `interrupt_unconfirmed` |
| The input line held text, or could not be read; nothing but the Esc was sent | `failed` with `input_not_empty` or `input_unknown` |
| The terminal runs another process than the one the question named; nothing was sent | `failed` with `process_changed` |
| The turn stopped and the process did not end; only the Esc and `/exit` were sent | `failed` with `exit_timeout` |

The effect sentence of `end` says that the Esc declines the open prompt under `dialog_open`, and that ending stops the
background work when `background` is not `false`. An `end` for a session whose commands the helper holds is saved for the
helper, which carries it out once (`answer_saved_for_helper`). `decide` counts `skipped` with `ended_by_user` as a success.

## Interrupt rules

1. The session is planned again. When it is already idle, it is applied normally and no continue prompt is sent.
2. Otherwise the script sends one Esc and waits up to 15 seconds for the turn record to leave busy. When it does not,
   the session is `failed` with `interrupt_unconfirmed`, nothing else is sent, and a second Esc is never sent.
3. When `background` is `false`, the script exits and resumes the session with the resume code (no `/reload-plugins`,
   no `/compact`) and notes `resumed_without_compaction`. When a resume check holds that back, it sends `/reload-plugins`
   alone, never `/compact`, and the note `resume_check_skipped:<check>` names the check.
4. Otherwise it sends `/reload-plugins` and, when the instructions are stale, `/compact` through the normal send
   path, because exiting would end the background work.
5. After the actions are confirmed, it sends one fixed English prompt asking the session to continue the work it was
   doing before the plugin update interrupted it, and reports `continue_prompt`. A session that failed gets no prompt; one
   handed to the helper keeps that duty, and the helper sends the prompt after its actions are confirmed.

## Codex sessions

When the install gate finds Codex rollouts with a turn in progress, `update` defers the Codex install with
`codex_turn_in_progress`, or with `update_deferred_active_session` when the session running the skill is in a turn,
and keeps `recovery_command` in the host result. The gate names every rollout modified in the last 30 minutes and every
rollout a live Codex process holds open, however long ago it was written. Each blocking run is reduced to one session,
and the script finds the origin of each:

| Run | Origin |
|---|---|
| A rollout an Orca session marker names | That Orca terminal. |
| A rollout no marker names | The Orca agent process found by following the parent chain of the one live Codex process that holds the rollout open. |
| A subagent rollout | The root thread, found through `parent_thread_id`. It counts as part of that root, gets no question of its own, and its end is waited for with the root's. |
| Any other run | `origin_unknown`. |

A run no marker names has `source` `exec` when it is non-interactive and any other `source` when it is interactive. A run
is stale when the last prompt of its origin session is more than 24 hours old. A prompt is a user-prompt record of the
origin's transcript or rollout, whoever sent it; tool results, task notifications, compaction summaries, and other records
the host writes itself are not prompts, and only the record's time is read. When that prompt cannot be read, the start
of the origin session's process judges the age, and a run with no origin is judged by its own start. An interactive
session is judged by its own last prompt.

| Blocking run | What `update` does |
|---|---|
| Non-interactive, no marker, not stale | Asks nothing. The run joins the install job as a `wait` session and is listed in `codex_install.auto_wait` with its origin and the note `auto_wait`. When only such runs block, `update` returns no question and the helper installs within its six-hour limit. |
| An Orca session with a terminal, an interactive run, or a stale run | Asks one `codex_install` question. |
| The session running the skill | Asks one question with `wait` and `skip` only. |

A question has the fields above with `reason` `codex_install`, the terminal and `worktree` of the session, and `background`
null. It also shows `origin` (terminal, host, and how it was found) or `origin_unknown`, `last_prompt` (its time, the age in
hours, and its basis: `last_prompt`, `origin_process_start`, or `run_start`), and `stale`. A rollout that no Codex session
marker names is `outside_orca`: `terminal` is null, `worktree` is its folder. The session running the skill has
`own_session`. Any `skip` answer skips the Codex install for the run, auto-wait runs included. Claude Code installs and
sessions are unaffected by every answer.

| Option | Effect |
|---|---|
| `wait` | Nothing is sent now. The detached helper installs once every `wait` session and run has ended its turn, resumes the Codex sessions on replaced plugin folders, and needs no rerun. |
| `interrupt` | Offered only for an Orca session other than the one running the skill. After every `wait` session is idle, the script presses Esc once, confirms the turn-abort record, installs, resumes the session, and asks it to continue. |
| `end` | Offered only for a stale session or run other than the one running the skill whose rollout one live process holds open, an Orca session included. It ends only that process and never resumes it; see the end steps. |
| `skip` | No Codex update this run; nothing is sent to any Codex session. |

A run outside Orca gets no `interrupt`, because no Esc reaches it. Under `wait`, the session running the skill is
resumed after its turn like any session on a replaced folder. The script types nothing else into a busy Codex session and
never uses `codex queue`.

One question per session per run: a question is keyed by the Orca terminal, or by the rollout of a run no marker names, and
its record carries every purpose it serves (the refresh reason or reasons, and `codex_install`). Its one answer applies to
both the refresh and the install. A later `apply`, the helper, or the install job reuses the saved answer and never asks
again; an `apply` that would ask a session whose question is still open adds its reason to that question, and one whose
question is answered gets the answer (`skip` skips it, any other answer waits for the session to go idle).

| Answer | Refresh | Install |
|---|---|---|
| `wait` | Waits for the turn to end. | Waits for that session. |
| `interrupt` | Interrupts, then applies. | Proceeds once the turn has stopped. |
| `skip` | Skips the session. | Skips the Codex install for the run. |
| `end` | Ends the session. | Counts it idle once ended. |

Run `decide` once for all Codex answers: every unanswered `codex_install` question needs an answer in that call
(`answers_incomplete`). For every question, an answer that is not among the `options` saved on that question is
`answer_invalid`. Any `skip` means no Codex update this run (`hosts.codex.decision` is `skip`, `codex_install.status` is
`skipped_by_user`). With only `interrupt` and `end` answers and no run waited for, the install runs in the foreground of
`decide`; with any `wait` answer or a run waited for, the detached helper carries it with a six-hour limit.

The install job, in this order:

1. Wait until every `wait` session's rollouts, and every waited-for run's, have recorded the end of their turns in their
   own records, however long ago they were written. A session closed in the middle of its turn never records that end:
   stop waiting for it once no live Codex process holds its rollout open and its last write is more than 30 minutes old,
   and keep waiting while the processes or their open files cannot be read. The session running the skill counts with the rollout found from its
   thread id; when none is found, `decide` refuses a `wait` or `interrupt` answer with `rollout_unknown`, and `skip` still
   works.
2. Send one Esc to each `interrupt` session that is still busy and still runs the conversation its question named, and
   confirm a turn-abort record. When none is recorded within 15 seconds, Orca rejects the Esc, or the terminal runs another
   conversation, send nothing more to that session and treat it as `wait`.
3. Carry out each `end` answer:
   - An Orca session is claimed and must still run the process the question named. It gets one Esc and must record a turn
     abort within 15 seconds; a lost rollout or a turn end without an abort does not count. `/exit` is sent only when the
     input line is empty, and the process must end within the resume's exit limit. It gets no resume line and no continue prompt.
   - A run no marker names gets a termination signal for its one process only, after the process is checked again to be
     the one recorded for its rollout (pid, start time, and path); its origin session is left untouched. A process that is
     gone or replaced gets no signal.

   | Result | Status | Install |
   |---|---|---|
   | The session or process ended | `skipped` with `ended_by_user` | Counts the session idle. |
   | The turn abort is not confirmed | `failed` with `interrupt_unconfirmed` | Treats it as `wait`. |
   | The abort is confirmed and the exit is not | `failed` with `exit_timeout` | Treats it as `wait`. |
   | The process was replaced or gone before the signal | `failed` with `process_changed` | Treats it as `wait`. |
   | The input line holds text or cannot be read | `failed` with `input_not_empty` or `input_unknown` | Treats it as `wait`. |
   | The terminal is gone, runs another conversation, or has no one agent process | `failed` with `terminal_gone`, `session_replaced`, or `session_process_unavailable` | Treats it as `wait`. |
   | The signal is refused or the process does not end | `failed` with `signal_refused` or `exit_timeout` | Treats it as `wait`. |

   `decide` counts `skipped` with `ended_by_user` as a success, as it does `skipped_by_user`, and a later `apply` leaves
   the ended session alone.
4. Recheck that the job is still pending and inside its limit and recheck the gate. A rollout whose process the job
   ended is not busy on this and every later recheck of the run while no live process holds it open. Then run the Codex
   marketplace update and installs as `update` does under the install lock; one caller installs a job. A companion that
   reports `error` fails the job.
5. Write the Codex host result without the error and save the new `script` path; use it for every later command, because
   the install deletes the old copy.
6. Plan the Codex sessions and resume the ones on replaced folders, the session that ran the skill included, except a
   session the job ended.
7. Send the continue prompt to the interrupted sessions only.

At the limit nothing is installed and `codex_install.status` is `not_idle_before_deadline`. The result in `decide` and
`status` holds `codex_install` with `status` (`pending`, `done`, `failed`, `skipped_by_user`, or
`not_idle_before_deadline`), the last gate `detail`, `auto_wait`, each interrupted session's state, and each `end` with
its `status` and `detail`.
