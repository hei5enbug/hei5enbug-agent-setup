# Remote compute

Choose where to run heavy work here. [Parallel runs](implementation-delegation.md#parallel-runs) still owns the
parallel limit, and [Orca worktree status](orca-worktree-status.md#cleanup-when-the-task-ends) owns cleanup eligibility.

## Check and ask

Run `python3 <Source directory>/scripts/remote_compute.py check` with a JSON object on stdin before the first heavy
command or session in the request. Pass `work` as one entry per concurrently planned build, test suite, data job,
or agent session. Each entry gives a unique `name`, `kind` (`build`, `test`, `data`, or `agent`), `cwd`,
`repository` (boolean), and `extra_files` (required unprotected inputs Git will not deliver, including tracked edits,
untracked inputs, and ignored version files). Set `placement` when the user already named or chose where to run.
Set `asked` or `heavy_started` when the request already had the question or started heavy work.

- When `probe_hosts` is true, run `orca host list --json`. Skip the local row. For each paired server, run
  `orca diagnostics memory --environment <name or id> --json` and take `result.host.availableMemory` in bytes.
  Read CPU count in a shell on that server if the snapshot omits it. For SSH, read both values over a confirmed SSH
  route or in a shell in an existing workspace on that SSH host. On Linux read `MemAvailable` in `/proc/meminfo` and
  `getconf _NPROCESSORS_ONLN`. On macOS read `memory_pressure -Q` and `sysctl -n hw.memsize hw.logicalcpu`.
  On Windows read `Win32_OperatingSystem.FreePhysicalMemory` in KiB and `[Environment]::ProcessorCount`.
  Close a probe terminal you opened once its probe exits. A failed memory read leaves the host out.
- For each reachable host with more available memory than local, confirm which pieces can reach it before offering
  them. Verify the target clone and a fetchable ref that contains the exact commit, or determine that a push is
  needed. For files Git will not deliver and for non-repository folders, confirm a file channel to that exact host,
  such as working SFTP or an authorized shared mount. An Orca pairing or workspace alone is insufficient evidence.
  Confirm an execution workspace and the required tools or a way to install them. Verify that the host already has
  any required [protected values](protected-values.md). If a required protected value is unavailable there, set a
  `blocker` and report the reason. Use the [new worktree contents rule](cross-repository.md#new-worktree-contents)
  for protected values in both worktrees and temporary folders.
- Run the script with `offer`. Pass the `check` result, the `host_list` JSON envelope, and `readings` keyed by
  host ID. Each reading gives `available_mib` (whole MiB, 1,048,576 bytes each), `cpu_count`, and `work`
  keyed by the original name.
  Give each piece of work its `commit` (`fetchable`, `push`, or `unknown` for repositories), confirmed
  `file_channel` when applicable, and specific `preparation` steps. Supply a `blocker` for another known reason
  it cannot move. When the parallel rule also calls for a question, pass `parallel` with its recommendation, reason,
  and planned peak. If no host probe is needed, omit `host_list` and `readings`.
- Turn the single `question` into one prompt before starting work. For each host in returned order, offer its
  commands with the current session staying local and its planned agent sessions when listed. Include keeping work
  local. Give local and remote available memory and logical CPU counts, the required preparation, any separate
  push approval, the local memory shortfall or pressure, and the reason for each blocked piece. Include the parallel
  choices in the same prompt when supplied. When every piece is blocked, omit location options and state in one line
  which work stays local and why. A null question with no blocked work needs no placement discussion.
- Record the explicit placement and applicable parallel choice before starting. Carry the question, choice, and whether
  heavy work started through continuations and compaction until the next request. Apply the chosen parallel limit and
  fit each concurrent batch to its host's available memory estimate. When the prompt names a remote host, discover
  that host and verify its inputs and execution workspace before preparing it, without asking where to run.

## Route and prepare

- For a paired server, use its `--environment <name or id>` on every Orca command. Discover its exact clone and
  workspace with `orca repo list` and `orca worktree list` on that environment.
- For SSH, select the ready project with `orca project setups --host ssh:<id>` and create its child worktree with
  `orca worktree create --project <project> --host ssh:<id>` when needed. Use
  `orca terminal create --worktree <exact SSH workspace selector>` so its shell runs on the SSH host.
  Discover workspaces with `orca worktree ps --environment local --json`. Match the row's `hostId` to the
  `ssh:<id>` from the selected host's `selector`.
  For the session start, use the host-qualified `identity:` selector from `address.worktree`.
  Read, send, wait, and close with `--terminal <returned handle>`. Keep the controlling environment local.
  For the exact argument vector, run the script with `route` and supply the selected `host` row and `command`
  as an array of Orca arguments without the executable, routing flags, or `--json`.
- A host choice authorizes preparation on that host. Ask first before changing tracked content or writing outside
  that host. A required push needs separate approval before it runs. If a step waits on a login, tell the user once
  and resume after the login completes.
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
  runtime. If the launch guard refuses it, report the refusal and follow the waiting rule there. Read shell output
  with `orca terminal read` using the same route. Capture the exit status and page with
  the returned cursor if output spans reads. Collect the requested result and retrieve files over the confirmed
  channel when authorized.
- Close the session's terminal after the command ends and no workload process of the session is still running
  there. Check for detached processes as well as the foreground command.
- Apply the linked worktree cleanup checks on the selected host before removing a temporary worktree. For a
  temporary folder, verify the same applicable conditions, including that it holds no remaining non-regenerable
  output and no process or listener is using it. Keep any workspace with unpushed work or a failed or uncertain
  cleanup check and name its path and reason in the final report.
