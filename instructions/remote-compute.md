# Remote compute

Choose where to run heavy work here. [Parallel runs](implementation-delegation.md#parallel-runs) still owns the
parallel limit, and [Orca worktree status](orca-worktree-status.md#cleanup-when-the-task-ends) owns cleanup eligibility.

## Check the current batch

- Run `python3 <Source directory>/scripts/remote_compute.py check` with JSON on stdin before each new heavy
  command or session and when memory pressure reaches warning or higher while a heavy command you started is still
  running. Include one entry per concurrently planned build, test suite, data job, or agent session in `work`.
  Give each entry a unique `name`, `kind` (`build`, `test`, `data`, or `agent`), `cwd`, `repository` (boolean),
  and `extra_files` (required unprotected inputs Git will not deliver, including tracked edits, untracked inputs,
  and ignored version files).
- Set `asked` only when the parallel question was answered, and keep that choice across continuations and
  compaction for the current request. Pass a user-named `placement` on the entries it covers. A batch-level
  `placement` applies to the supplied batch alone. For active or externally killed commands set `state` to
  `running` or `killed`. List known running heavy jobs outside the batch by name in `running_jobs`.
- When `probe_hosts` is true, use the `hosts` and `paired_memory` fields of `check`'s `discovery` result. Read memory
  and CPU only for the SSH IDs in its `ssh_needing_readings` list. Use a confirmed SSH route or a shell
  in an existing workspace on the host. On Linux read `MemAvailable` in `/proc/meminfo` and
  `getconf _NPROCESSORS_ONLN`. On macOS read `memory_pressure -Q` and `sysctl -n hw.memsize hw.logicalcpu`.
  On Windows read `Win32_OperatingSystem.FreePhysicalMemory` in KiB and `[Environment]::ProcessorCount`.
  Close a probe terminal you opened once its probe exits. Omit a memory reading if the probe fails.
- Before using a host whose `kind` is `herdr`, a `needs_login` entry, or `machine_commands` in the `discovery` result, read
  [Herdr hosts](herdr-hosts.md).
- When `probe_hosts` is false, use its `reason`. The result describes why this batch skips discovery and gives
  no evidence about which hosts exist.

## Automatic placement

- When a separate coding agent session is needed under the [delegation rules](session/common.md#delegation), start it
  locally unless the user names a remote host or the work needs another execution environment. If the
  [launch guard](cross-repository.md#session-placement) denies a local start for low memory and names a paired
  environment with room, start the session there now without asking. The same holds for a Herdr machine it names. For any user-named remote placement, discover
  that host and verify its inputs and workspace before preparing it.
- For each command and discovered host with room, verify the exact commit in the target clone against a fetchable ref, or
  determine that a push is needed. Confirm a file channel when Git cannot deliver all files or when moving active
  work. Confirm a temporary execution workspace and the required tools or a way to install them. Verify that the
  host already has the required [protected values](protected-values.md).
  Use the [new worktree contents rule](cross-repository.md#new-worktree-contents)
  for protected values in both worktrees and temporary folders.
- Run the script with `offer`. Pass the `check` result and any `readings` keyed by discovered host ID.
  Supply `available_mib` (whole MiB, 1,048,576 bytes each) for SSH hosts, known `cpu_count`, and `work` evidence
  keyed by the original command name. Give each command its `commit` (`fetchable`, `push`, or `unknown`
  for repositories), confirmed `workspace`, `protected_values_ready` (true if the host has all required
  values or the command requires none), confirmed `file_channel` when applicable, and `preparation` steps.
  Supply `approval` for a known step requiring approval. Set a `blocker` only from a check run on that host in the
  current request. State which requirement the check found missing and never use `blocker` for connection state.
  When the parallel rule calls for a question, pass `parallel` with its recommendation, reason, and planned peak.
  If no host probe is needed, omit `readings`.
- Run each ready command at its selected `placement`. The script reserves memory for each new execution and
  selects the eligible host with the most memory remaining. Local placement for a new command requires normal
  pressure and enough memory. The local available memory already accounts for commands running there. State each
  automatic remote placement in one line using its `line`, which gives the reason and each host's available memory.
- Ask once for commands in `question`. Include the connection state and reasons reported for each host.
  For a required approval, ask before that step and apply the answer only to the affected commands.
  If no host has room or every host is blocked, offer running locally anyway and, if a known heavy job is
  running, waiting for that job by name.
  Without a known running job, offer running locally or skipping the command for now. Present any
  `parallel_question` alongside these decisions with the [parallel choices](implementation-delegation.md#parallel-runs).
  Record the answer for the affected commands and use it in later checks of those commands only.

## Running and interrupted commands

- If `check` finds pressure or a shortfall while a heavy command you started is running, confirm a host with room,
  its file channel, and its staging folder before stopping the local process. Set `finished_results_saved` true
  only after checking that every finished result is saved and can move. If the running process holds results
  that stopping it would lose, ask before stopping. After stopping, verify which parts finished before sending
  the saved results. On the selected host continue only the unfinished part.
  When the file channel probe fails, keep the job running locally and report the reason in one line.
- When a command you or a child run started ends on a signal the session did not send, use `killed` and keep
  the command off the local machine even after pressure drops or a later retry. Run it on a ready remote host.
  Ask for approval if an otherwise ready remote host needs it. If no remote host can run the command, report
  that it did not finish and why using its blocked line.

## Child runs

- When you start `role_runner.py qa` or any implementation worker run (`role_runner.py implementation`,
  `role_runner.py worker`, or `role_runner.py agent --name worker`), pass `--remote-plan <file>` with JSON
  `commands`: one `{"command": "<exact text>", "kind": "build|test|data"}` per heavy check command the child will
  run. Pass `--no-heavy-commands` instead only when the run starts none. The child runs every such command through
  the runner, which moves only a listed command, rereads local memory before it starts and while a build or test
  runs, and stops and reruns a build or test on another host without asking.
- The child runner discovers hosts when its `check` sets `probe_hosts`. Add `hosts` entries for the discovered
  hosts for which you have evidence in this request. Give each entry its `host_id`, `available_mib` for SSH,
  known `cpu_count`, and `work` evidence keyed by the exact text in `commands`. Use the same command evidence
  as for `offer`. Set `workspace` to the Orca selector where a terminal opens. The `file_channel` holds the confirmed
  `send` argument list, run locally with `{archive}` for the snapshot, and the `receive` shell text, run on the host
  with `{folder}` for the new temporary folder and `{name}` for the archive file name. Set `commit` to `push` when
  the move needs a push.
- When `evidence.remote_decisions` in the run's status holds a decision other than `skipped`, ask the user once
  as in Automatic placement. Restart with `"placement": "local"` on the command to run it locally or
  `"placement": "skip"` to skip it. For an approved step, do it and update the host evidence before restarting.
- Open a page that the user reviews in the browser through Aside on the local machine that ran the command, never
  on a remote host.
- When you or a child run moved a build or test to another host during the request, as its `remote_moves`
  evidence shows, recommend at the very end of all work one improvement task that makes that build or test more
  efficient, and ask the user with the question tool whether to do it.

## File channels

- Confirm the channel to the exact host. An Orca pairing or workspace alone gives no transfer evidence. When
  SFTP and authorized shared mounts are unavailable, look for a transfer both machines already have, such as
  Tailscale Taildrop or a sync folder both mount.
- Confirm a channel only after a small probe file travels to the host and back. Receive each leg in a directory
  the session may already write, such as its scratch folder or the temporary folder it created on that host,
  and verify the received file before using the channel for work. For Taildrop, use
  `tailscale file cp <probe> <peer>:` on the sender and `tailscale file get --wait=false <folder>` on the receiver.
- Send one archive from an explicit list of required unprotected files and saved results. Omit protected values
  and entire folders. For regular files, use `remote_compute.py archive` with JSON keys `cwd`, `files` (relative
  file names), and `archive` (a new file in scratch). Verify the list's contents are unprotected before archiving.

## Route and prepare

- For a paired server, use `--on "<environment name>"` with `orca orchestration worker-start`, and
  `--environment <name or id>` with other Orca commands. `worker-start` rejects `--environment` with
  `consumer_fenced` when the Run coordinator is not bound to that environment. When a memory denial names a paired server,
  retry the same `worker-start` with `--on` as the very next command. Skip discovery for this retry. For other placements, find the
  clone and workspace with `orca repo list` and `orca worktree list` on that environment.
- For SSH, select the ready project with `orca project setups --host ssh:<id>` and create its child worktree with
  `orca worktree create --project <project> --host ssh:<id> --json` alone when needed. Use
  `orca terminal create --worktree <exact SSH workspace selector>` so its shell runs on the SSH host.
  Discover workspaces with `orca worktree ps --environment local --json`. Match the row's `hostId` to the
  `ssh:<id>` from the selected host's `selector`.
  For the session start, use the host-qualified `identity:` selector from `address.worktree`.
  Read, send, wait, and close with `--terminal <returned handle>`. Keep the controlling environment local.
  For the exact argument vector, run the script with `route` and supply the selected `host` row and `command`
  as an array of Orca arguments without the executable, routing flags, or `--json`.
- Host discovery and verification need no approval, including fetching in the clone and creating a temporary
  worktree that leaves its branch and working files alone. Ask before a push, a change to the clone's branch or
  tracked files, or a write outside the chosen host. If a step waits on a login, tell the user once and resume
  after the login completes.
- In a repository, run `git --no-pager -C <clone> fetch <remote> <ref>` on the chosen host and verify the required
  commit. Use a ref that resolves to that exact commit as `--base-branch` and `--setup skip` for the new child worktree.
  Confirm its HEAD matches the required commit before copying files or running work. Leave the main clone's branch
  and working files alone. For a non-repository job, create a temporary directory there with `mktemp -d` or its
  host-native equivalent and copy only the required unprotected files over the confirmed channel. Run the job there.
- Transfer the required unprotected inputs Git did not deliver, such as an ignored `.tool-versions` file.
  Check the named versions on the host. Install missing versions with the local machine's version manager without
  asking again. Verify executable paths and complete the install to match the local layout, including any missing
  `bin` link in a runtime installation. Set required variables such as `JAVA_HOME` explicitly when running the
  command or starting the agent. Use `git --no-pager` for each Git command.

## Run, collect, and clean up

- Start the command in the prepared directory in a terminal the session opened. For a new agent session, follow
  [session placement](cross-repository.md#session-placement) on the chosen host with the prepared directory and
  runtime. If the launch guard refuses it, report the refusal and follow the low-memory rule there. Read shell output
  with `orca terminal read` using the same route. Capture the exit status and page with
  the returned cursor if output spans reads. Collect the requested result and retrieve files over the confirmed
  channel when authorized.
- Close the session's terminal after the command ends and no workload process of the session is still running
  there. Check for detached processes as well as the foreground command.
- Apply the linked worktree cleanup checks on the selected host before removing a temporary worktree. For a
  temporary folder, verify the same applicable conditions, including that it holds no remaining non-regenerable
  output and no process or listener is using it. Keep any workspace with unpushed work or a failed or uncertain
  cleanup check and name its path and reason in the final report.
