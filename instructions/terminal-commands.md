# Commands in their own terminal

Read this before starting a command that must continue after the session exits or is resumed, or a long command whose end the
host does not report. [Which app](cross-repository.md#which-app) decides between Orca and Herdr. Any other command keeps the
host's own background command and gets no terminal.

| Case | In a Herdr terminal | In Orca |
|---|---|---|
| The host does not report the end | `hc run --bg --name <name> <command>` | The host's own way to run and read a command |
| The command must outlive the session | `hc run --bg --outlive-parent --name <name> <command>` | A standalone `orca terminal create --title "<name>" --command '<command>; echo "exit code: $?"' --json` |

- Run the start command alone, so that the status hook records the terminal as this session's. `<command>` in Herdr is a
  program with its arguments; wrap shell syntax as `sh -c '<text>'`.
- Without `--outlive-parent`, Herdr ends the command when this session's program ends. When the command ends first, Herdr submits
  a note such as `<hc>t2 build exited (exit 3). Read: hc read t2</hc>` as this session's next input. Continue with other work
  or end the turn until then, and query no status meanwhile.
- When a result is needed within the turn, run one `hc wait <terminal>` per tool call and no loop, because messages to this
  session arrive only between tool calls.
- For a command that outlives the session, tell the user the terminal's name, in Orca also its handle, and what it runs. The Herdr
  name or the Orca handle in the reply also keeps the terminal open through the cleanup of the turn's end.
- The note holds only the exit code and at most the last lines. Before reporting, read the output with
  `hc read <terminal> --lines 1000`, or with `orca terminal read --terminal <handle> --json`. An exit code other than 0 is a
  failure: report it as failed, with the code and the lines that show why.
- After reading the output, close the terminal with
  `python3 <Source directory>/scripts/orca_status_hook.py close-terminal <terminal>`. A later session that did not create the
  terminal reads the result and leaves the closing to the user.
