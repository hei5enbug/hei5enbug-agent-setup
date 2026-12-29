# Herdr sessions in a refresh

Read this before reporting a session whose `app` is `herdr`, or an `apps` entry with `read: false`. The workflow, the
statuses, and the decision whether a session needs a reload or a compaction are the same as for Orca. The differences are:

- **Sessions.** The script reads the terminals of the Herdr core that already runs on this machine, wherever the skill runs,
  and never starts one. `terminal` in a report is the Herdr address, such as `t7`. A second core that uses another socket is
  not read. When one app cannot be read, `apps` names it with a `reason` and the other app's sessions still get the update.
- **Sending.** A command goes only to a session whose turn record says idle, that reports neither `blocked` nor `error`, and
  whose input line is empty. The script never clears, restores, or probes typed text, sends no key, and passes no `--force`.
  A session with typed text is `deferred`, and at the deadline `skipped` with `unsent_input`. `agent_blocked` means that the
  agent waits for a person: tell the user which terminal waits.
- **Busy sessions.** Nothing is queued into a busy session. It is `deferred`, and the detached helper waits with `hc wait`. No
  question is asked for it, also when its last prompt is old.
- **Resume.** An agent inside a shell resumes in that shell. An agent that is its terminal's first process ends the terminal
  when it exits, so the script starts the resume line in a new terminal with the same folder, name, labels, and parent. Report
  both addresses, `previous_terminal` and `terminal`. The old terminal stays in Herdr's list as finished. With the status
  `failed`, `terminal_handle` and `resume_line` tell the user what to run. The approval rules do not change.
- **Codex install question.** `app` is `herdr` and `terminal` is the address. Only `wait` and `skip` are offered, because the
  other answers need a key.
- **Orphans.** A Herdr terminal without a tab is a normal state, so it is never offered for closing.
- **By hand.** Never finish a Herdr session by typing into it. Ask the user to run the command there.
