# Herdr hosts

Rules of [remote compute](remote-compute.md) for a machine added to Herdr. Everything that file says stays in force unless
a line here replaces it. In every command, `<name>` is the host's `name`.

- **Discovery.** `check` lists the machines only when a Herdr core already runs, and reads their memory and CPU count
  itself, so pass no `available_mib` for them. For each `needs_login` entry, tell the user once in the request that the
  machine needs a login and give its `command`. It is no candidate until then.
- **One machine in both apps.** When `discovery` has `machine_commands`, run the command for each Orca host's system while
  you read that host, and pass its output as `machine` in that host's `readings`. `offer` then counts rows of the same
  machine as one host. When a value cannot be read, leave it out; the script compares addresses.
- **Folder and file channel.** Run `python3 <Source directory>/scripts/remote_compute.py probe` with `{"machine": "<name>"}`
  on stdin. It opens a temporary folder on the machine and sends a probe file there and back. Pass its `workspace` and
  `file_channel` as the evidence, or its `blocker`, which rules the machine out: `offer` takes
  `{"check": <check result>, "readings": {"<host id>": {"work": {"<command name>": {<evidence>}}}}}`. No Orca workspace is needed. Transfer files
  with the two printed commands and compare the checksum of each received file.
- **Prepare.** Run the steps of "Route and prepare" there with `hc exec --on <name> --cwd <folder> <command>`, which prints
  the exact output, returns the exit code, and stops after at most 600 seconds. In a repository, clone it inside the
  folder, or add a detached worktree there and remove it with `git worktree remove` before `clean`, and check out the exact
  commit.
- **Run.** Start the command with the `run` text that `probe` printed, followed by the command, and keep the returned address.
  Its label marks the terminal as this run's for `clean`. Wait with `hc wait <address>`. Its `exit_code` decides the result: 0 passed, any other value failed, and none means that a signal
  ended it. Report a failure as failed with its exit code. Read the output with `hc read <address> --lines 10000`. A terminal
  keeps only part of a long output (`"complete": false` with `--json`), so for a long one redirect the output to a file in
  the folder and fetch that file.
- **Agent session.** Start it with `hc run --bg --on <name>` under the start rules of [Herdr sessions](herdr-sessions.md).
- **Clean up.** After collecting the results, run `remote_compute.py clean` with `{"machine": "<name>", "workspace": "<folder>"}`.
  It removes the finished terminals with that label and then the folder, and nothing else. With `kept`, report the
  path and the reason.
- **Child runs.** In a `--remote-plan` entry for a Herdr host, leave out `workspace`, `file_channel`, and `available_mib`. The
  runner opens the folder, checks it with a probe file, runs the command, and cleans up.
