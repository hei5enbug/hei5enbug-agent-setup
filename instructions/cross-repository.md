# Cross-repository work

Read this before changing files in a Git repository other than the working repository, the one that holds the
session's working directory, before starting an agent session, and before messaging another agent session.
Reading another repository needs none of it.

Make the change in a worktree of the target repository on this task's branch, never in a checkout on another branch,
such as a main clone on the default branch, which may hold other work. Whoever makes the change follows the target
repository's instructions, hooks, and branch rules.

## Which app

Start, message, and hand off to sessions in the app this session runs in, also when the other app is open. An app the user
names wins.

| Environment | App |
|---|---|
| Only `ORCA_TERMINAL_HANDLE` is set | Orca |
| Only `HC_TERMINAL_ID` is set | Herdr |
| Both or neither | The `app` that `python3 <Source directory>/scripts/session_app.py` prints. `null` means neither runs: follow "Without Orca or Herdr". |

When the app is Herdr, read [Herdr sessions](herdr-sessions.md) and use its commands in place of every `orca` command below.

## Orca worktree

Use the Orca CLI when the app is Orca. For a flag this file does not give, run
`orca skills get orca-cli` once. Before starting work in Orca on a task that changes more than one repository, or
joining such a task, read [Orca worktree groups](orca-groups.md).

### Session placement

For a ticket that changes several repositories, choose who does each member's work under
[Grouping](orca-groups.md#grouping). The placement rules below apply when that work needs an Orca session.

Start every new agent session under a workspace that Orca already lists for its repository, in this repository as
in another one; never create an independent top-level worktree while one exists. A repository's workspace is the
entry whose path is its clone in `orca worktree list --repo id:<repoId> --json`. The parent of every new worktree is its
own repository's workspace, `id:<repoId>::<clone path>`, or `active` only when the current worktree is that workspace,
unless the user names an Orca folder workspace to group a ticket's worktrees under: then the parent is that folder,
`--parent-worktree folder:<id>`, on `orca worktree create` or `orca worktree set`. Never put a worktree under another
repository's worktree, also in a task that changes several repositories; the ticket ties those worktrees, as in
[Orca worktree groups](orca-groups.md). A plugin hook denies such a parent.

- A session that edits no file runs in the current worktree for the working repository, or in the target's workspace
  for another repository. Start it as "Starting an agent in a terminal" says, or use Orca orchestration
  `worker-start --worktree current --model <id> --effort <level>` in the working repository.
- A session that edits files gets a child worktree through steps 2 to 6 below. With Orca orchestration in the working
  repository, use `worker-start --worktree new-child --name <branch> --base-branch <base> --model <id> --effort
  <level>` and apply step 4; never `new-top-level`.
- Before creating, reuse the task's existing worktree and its idle shell; never reuse another task's active session
  or give up a branch the work must keep separate. A plugin hook denies a create that repeats an existing worktree's
  name and a new shell tab beside this session's idle shell.
- Create an Orca workspace only for a worktree that will hold an agent session. When a session in an Orca terminal
  needs a branch worktree on this machine and only that session, its native subagents, or child runs and scripts that
  open no Orca terminal will work there, create it with `git -C <clone> worktree add <path> -b <branch> <base>`, at a
  path that does not exist and lies outside every existing checkout, also for each member of a task that changes
  several repositories. Run it alone with literal values: the hooks record a worktree created only that way, so the
  cleanup finds it. A plugin hook denies another form, an existing path, and the host's own worktree tool such as
  `EnterWorktree`.
- Create a workspace with `orca worktree create ... --agent <host> --model <id> --effort <level> --parent-worktree
  active --json` when an agent session will run there, the user asks for a workspace, or the worktree is on another
  host, where [remote compute](remote-compute.md) needs a workspace to open a shell. Run it alone with literal values
  and `--json`. When the agent starts there in a later step, replace the agent options with the prefix
  `HEI5ENBUG_WORKSPACE_FOR=session`, and when the user asked for the workspace, with `HEI5ENBUG_WORKSPACE_FOR=user`. A
  plugin hook denies a create for this machine without one of them, and gives the equivalent `git worktree add`.
- A session start is `orca worktree create` with `--agent`, `orca agent launch`, `orca orchestration worker-start`,
  or `orca terminal create` or `orca terminal send` that runs `claude` or `codex`. Every one names the new session's
  model and effort by its role unless the user's latest prompt names them:

  | Role of the new session | Claude Code | Codex |
  |---|---|---|
  | Implementation worker: a bounded change it is told to make and report back | `claude-sonnet-5-6`, `high` | the `codex_worker_model` and `codex_worker_effort` settings; with `auto`, the model that [Worker model by difficulty](model-routing.md#worker-model-by-difficulty) gives |
  | Any other session: one that takes over or coordinates work, files an issue, reviews, or whose role is unclear | `claude-opus-5-6`, `high` | the registry `gpt-sol` pin, `high` |

  For Fable or Astra, require an explicit user request or verified approval for this session start.
  `--model <id> --effort <level>` carries the pair on the three Orca commands and on a `claude` command. On a
  `codex` command the pair is `-m <id> -c model_reasoning_effort="<level>"`. A plugin hook denies a start that names no
  model or a reserved model without that request. For plugin roles, apply [Astra use](model-routing.md#astra-use).
- When the plugin denies a session start for low memory, follow [remote compute](remote-compute.md). If no suitable
  environment has room, the session cannot start. Report only the blocked task and continue independent work.
  Do not poll memory.
- For a repository that Orca lists no workspace for, create the worktree with a parent, then run
  `orca worktree set --worktree id:<worktree id> --no-parent --json`. A plugin hook denies a top-level create.

1. Find the target in `orca repo list --json`. Register an existing local clone with `orca repo add --path <path>`.
   When no local clone exists, ask the user where to clone it.
2. Choose the branch name and base before creating anything, from the first source that covers the target: a loaded
   skill or plugin rule, the target's `AGENTS.md` or `CLAUDE.md`, then a short task-named branch on the repository's
   default base. Fetch the base from its remote first.
3. `<host>` is `claude` on Claude Code and `codex` on Codex, and `<id>` and `<level>` come from the table in
   "Session placement": a handoff takes over work, so it takes the row of any other session. `<host command>` is
   `<host> --model <id> --effort <level>`, and on Codex `codex -m <id> -c model_reasoning_effort="<level>"`. `<clone>` is the target's path in `orca repo list`, and
   the target's workspace is the entry with that path in `orca worktree list --repo id:<repoId> --json`. Look for a
   worktree on the chosen branch in `git -C <clone> worktree list --porcelain`, then take the first case that applies:
   - The worktree has its own entry in the Orca list: check `orca terminal list --worktree id:<worktree id> --json`.
     If an agent terminal is open there, ask the user whether to send the brief to it. Otherwise start the agent as
     "Starting an agent in a terminal" says and continue at step 5.
   - The worktree has no entry of its own, as a Git-only worktree made under "Session placement" has not: it sits
     inside the workspace, and Orca cannot tell which of the workspace's terminals runs in it. Do not create a second
     worktree. Show the user the workspace's terminal titles and ask whether to send the brief
     to one of them or to start the agent there as "Starting an agent in a terminal" says. Use
     `cd '<worktree path>' && <host command>` as the launch command and `--title <branch>` if creating a terminal.
   - No worktree is on the branch: run `orca worktree create --repo id:<repoId> --name <branch> --base-branch <base>
     --agent <host> --model <id> --effort <level> --parent-worktree <parent> --json` with the parent from "Session
     placement". Pass no `--prompt`.
4. After `orca worktree create`, Orca names the new branch itself, with its configured prefix and `/` replaced. When
   the result's `branch` differs from the chosen name and that branch does not exist yet, run
   `git -C <worktree path> branch -m <branch>`. When it already exists locally or on `origin`, run
   `git -C <worktree path> switch <branch>`, then delete Orca's unused branch with
   `git -C <worktree path> branch -D <Orca branch>`. Confirm the name in `orca worktree list`, because
   `orca worktree show` can still report the old one.
5. Use the handle of the terminal that you used or created. After `orca worktree create`, find the agent terminal with
   `orca terminal list --worktree id:<worktree id> --json`.
6. Queue the brief with `--type handoff` as "Messaging another session" says. The brief states the
   goal, the evidence found so far with file paths, the branch and base, and the acceptance checks. Its decisions field
   quotes each decision the user or coordinator already made that constrains the task, with where it was made. Write
   `Decisions: none` when there are none. Label a decision made after the handoff as a decision when sending it.
   The recipient treats it as part of the brief for the rest of the task and copies the full decision verbatim into
   the report when it constrains the result. A brief for one result also follows "Handoff for one result". Continue
   once Orca queues the brief.

### Starting an agent in a terminal

- Confirm the terminal list places the shell in the intended worktree on the intended execution host. A never-used
  shell runs only its shell. Its output read has `truncated: false`, no `limited: true`, and no earlier command. Its
  `orca terminal read --terminal <handle> --screen --json` shows only a shell prompt with an empty input line. Read
  the screen last and leave the shell alone if any check fails or is uncertain.
- To start an agent in an existing workspace or worktree with a never-used shell, use
  `orca terminal send --terminal <handle> --text "<host command>" --enter --json` and use that handle in step 5.
  Otherwise use `orca terminal create --worktree id:<id> --command "<host command>" --json`.
- The Orca status hook closes never-used sibling shells at a session's first prompt.

### First terminal of a worktree used outside Orca terminals

- A worktree that only a native subagent, child run, or script uses needs no workspace and has no first terminal:
  create it with `git worktree add` as "Session placement" says. This section applies to a workspace that was created
  for the user without `--agent`.
- Create it with a standalone `HEI5ENBUG_WORKSPACE_FOR=user orca worktree create ... --json` without `--agent`. When it
  succeeds, run `python3 <Source directory>/scripts/orca_status_hook.py close-first '<worktree id>'` before starting
  the child run or script. Use the ID from that create. The helper checks that this session recorded the first
  terminal from the fresh create, the host and PTY still match, and the worktree has only that terminal. It reads
  Orca's terminal list from the host that owns the worktree, so a paired server that Orca omits from the list does not
  stop it. It checks for a never-used shell as above, with complete output and the screen read last.
- Leave the first terminal open when a retry joined or replayed the create, or when the helper cannot confirm
  ownership, exclusive use, or a never-used shell. The helper prints the check that stopped it in one line. Create a
  terminal later if the work needs one.

### Shell terminals created by this session

- Use a standalone `orca terminal create ... --json`, or a workspace creation in the form "Session placement" gives,
  so the status hook can record the terminal from the fresh creation. That record is the proof of ownership.
- When the terminal's command finishes, read its output, then immediately run
  `python3 <Source directory>/scripts/orca_status_hook.py close-terminal '<handle>'` without asking. It closes the
  recorded shell only if its PTY still matches, its screen shows an empty input line, and only its shell runs.
- Before directing the user to a terminal, run
  `python3 <Source directory>/scripts/orca_status_hook.py keep-terminal '<handle>'` to keep it open through cleanup.
  If it cannot record that protection, leave the terminal alone and share the result in the reply.
- Before the final report, apply [task-end cleanup](orca-worktree-status.md#cleanup-when-the-task-ends) to the
  remaining recorded terminals, including shells in main clones. Leave shells open when a check fails.

### Handoff for one result

- A brief for one result names the sender's terminal as the report destination. When the sender created the
  delegate's terminal for the handoff or started the agent in a never-used shell, the brief ends with
  "This terminal belongs to the handoff; close it after your report." Leave that sentence out when sending the
  brief to a terminal that already ran an agent.
- The delegate runs "Cleanup when the task ends" in [Orca worktree status](orca-worktree-status.md) for its repository
  and follows "Answering whether the session can end" in [session cleanup](session-cleanup.md) before reporting.
  It sends the result and each kept worktree's name and reason with
  `orca orchestration send --to <sender handle> --from "$ORCA_TERMINAL_HANDLE" --subject "Result" --body-file -
  --type status --json`, with the report on stdin.
- If the brief identifies the terminal as handoff-owned, the delegate runs
  `python3 <plugin-root>/scripts/orca_session_exit.py --handoff-owned` once after delivering the report and ends the turn.
  The helper confirms the agent exited to a shell prompt before closing the terminal.
  Leave the session running if the brief omits ownership, delivery fails, a remaining item blocks ending, a question
  or approval prompt is open, or background work still runs. If possible, tell the sender what kept it open.
  If scheduling or confirming the exit fails, use the [session cleanup](session-cleanup.md) fallback.
- Once the delegate's terminal closes, the sender applies "Cleanup when the task ends" to the delegate's child
  worktree. The Orca status hook also checks a child the sender created under "After the handoff".

## Messaging another session

- Send every message to another agent with `orca orchestration send --to <handle> --subject "<subject>" --body-file - --json`,
  with the message on stdin. Add `--on <server>` for a paired server. Orca can hold delivery while the recipient
  is answering a prompt or has unsent input. The recipient reads its own mail with
  `orca orchestration check --terminal "$ORCA_TERMINAL_HANDLE" --json` when notified.
- If the send reports held delivery, use the status and observation from the hook when present.
  Report the subject, recipient, and what the hook or screen showed. Say that Orca queued the message and delivery is
  held. If you show the content, label it `Message:` (`메시지:` in Korean). Omit delivery claims and conditions for
  arrival. Leave the queued message and terminal input alone.
  If the hook gives no observation, read the screen with
  `orca terminal read --terminal <handle> --screen --json`. For a paired server, route this lookup with
  `--environment <server>`, using the server named in the send's `--on`. Take the first matching action.

  | Recipient state | Sender action |
  |---|---|
  | Unsent text other than Orca's exact wake notice for that terminal | Leave the input untouched and tell the user which terminal has unsent input. |
  | Claude Code is watching its own Orca inbox | Let the recipient's hook handle the wake. |
  | Paired-server recipient whose turn state you still need | Follow the paired-server check below. |
  | A dialog is open, or the draft, rendered screen, or turn record is unreadable or inconclusive | Leave the terminal to the user. Report the held message, the terminal, and what you could establish. |
  | The recipient is running a turn | Send no terminal input. If still waiting for a reply at your next check, read the screen again and apply this table. |
  | Local Codex, idle, with an empty composer, an exact Orca wake notice in `draft`, and a current thread record | The held-mail hook queues a mailbox check notice with `codex queue`. Leave terminal input untouched. |
  | Any other recipient | Leave the terminal untouched and tell the user the message is held. |

  For the paired-server check, first rely on the recipient's mailbox hook when it is active. If you still need turn state,
  create a model-free shell on that server with `orca terminal create --environment <server> --worktree <selector> --json`.
  Run `python3 <plugin-root>/scripts/orca_held_mail.py inspect <handle>` there, using the plugin path on that server.
  The script reads the same local terminal marker and turn record it uses on this machine.
  Read its output and close the shell you created. Leave all existing sessions untouched.
  If the script leaves the needed state unresolved, use a separate read-only session you create on that server with
  `claude-haiku-5-5` or `gpt-6-luna`. Close that session once checked.
- Use `orca terminal send` only for a shell or a host command such as `/exit` or
  `/reload-plugins`. Read the target screen first. Type only at the expected prompt with no dialog and no draft
  beyond a host suggestion. On a local Claude Code terminal, text in the input line is a host suggestion only when
  `python3 <Source directory>/scripts/orca_send_guard.py classify --terminal '<handle>'` prints `suggestion`; on
  `text` or `unknown`, leave the input untouched and report it. A suggestion is never consent or proof of completion.
- Judge a reply by its last message and status line, never by its task list, which can stay stale.

## Without Orca or Herdr

When neither Orca nor Herdr is available, ask once whether to use a plain Git worktree. On approval, choose the
branch as in step 2, and pick a path outside every existing checkout. Run
`git -C <target> worktree add -b <branch> <path> <base>` for a new branch, or
`git -C <target> worktree add <path> <branch>` for one that exists locally or on `origin`. Read the target's
`AGENTS.md` or `CLAUDE.md`, and make the change there from this session. Without approval,
stop the cross-repository change and report it.

## New worktree contents

A new worktree has no ignored files, such as `.env` or local settings, and no installed dependencies. Never copy a
protected value into it; the session that needs the file reports it to the user.

## After the handoff

- When the working repository has nothing left for the current request, check the session's remaining items as
  [session cleanup](session-cleanup.md) says, and only when none remains recommend in one line that the user continue
  in the target worktree's session and end this one; otherwise act on or ask about the items instead of recommending.
- End your own agent only when the user chooses to end it under [session cleanup](session-cleanup.md) or when
  "Handoff for one result" applies. End a child session you started only when the cleanup below or "Cleanup of
  finished members" allows it.
- Otherwise continue the remaining work and read the delegate's report from the queue when needed.
- When the task ends, finished child worktrees of this repository and of the task's ticket are removed as "Cleanup
  when the task ends" in [Orca worktree status](orca-worktree-status.md) says, whichever session started them, and
  the two bullets below apply only to a child worktree this session started before then.
- For a member of a group, the cleanup in [Orca worktree groups](orca-groups.md) replaces the merged-work bullet
  below; the unused-worktree bullet after it applies to a member too.
- When a child session that this session started has its work merged into the base, close its terminal and, when
  this session created its child worktree, apply "Cleanup when the task ends" to that worktree. Name each in the
  reply. Never close the workspace clone, the current worktree, the base branch, or a remote branch. First confirm that the terminal is idle with no open question, approval prompt, typed input, or remaining
  background work, that the worktree has no uncommitted change, that the base holds the
  content of every commit of the branch, including commits applied under another hash, and that
  `git status --porcelain --ignored` lists only regenerable caches such as `__pycache__`, `.pytest_cache`, or
  `node_modules`. When a check fails, offer once instead and list the ignored files; remove only what the user
  approves, and otherwise remove a worktree or branch only when the user asks.
- Follow [Cleanup when the task ends](orca-worktree-status.md#cleanup-when-the-task-ends) for the Orca status
  hook's removal checks and what remains to check. The final report names each worktree the hook removed or kept,
  with the base or commit that holds its work or the check that kept it.
