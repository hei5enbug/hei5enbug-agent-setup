# Delegation

Rules for handing the issue to a session in the owning plugin's repository. Read this before drafting when Orca or Herdr
runs and this session is not working in that repository. The handoff sends drafting, the duplicate search, filing, and
verification away, so the original session returns to its task.

Take the app from [Which app](../../../instructions/cross-repository.md#which-app). When it is Herdr, apply the table in
"In Herdr" at the end of this file in place of each Orca command below.

## Decide

Take `plugin_name` from the `find_tracker.py` result. The owning repository is the registered repository in
`orca repo list --json` whose clone holds a `.claude-plugin/plugin.json` or `.codex-plugin/plugin.json` naming that
plugin. This session already works in it when the Git root of its working directory holds such a manifest with that name;
then skip this file and continue in this session.

File the issue in this session, and say why in one line, when any of these holds:

- Orca lists no workspace for the owning repository: its clone or one of its worktrees in
  `orca worktree list --repo id:<repoId> --json`.
- `ORCA_TERMINAL_HANDLE` is unset, or the marker in "Original session" has no `transcript_path`.
- The message in "Hand off" is not queued, or no delegate session can be started or found.

## Find the delegate

`<host>` is `claude` on Claude Code and `codex` on Codex; use only a session of the same host as this one.

1. List the terminals of the workspace and of each of its worktrees with
   `orca terminal list --worktree id:<workspace id> --json`.
2. Take the first agent terminal of `<host>`.
3. When none is listed, follow [Starting an agent in a terminal](../../../instructions/cross-repository.md#starting-an-agent-in-a-terminal)
   in the owning workspace. Use the model and effort for any other session in
   [Session placement](../../../instructions/cross-repository.md#session-placement).

## Original session

The session-start hook records each interactive Orca terminal in
`$ORCA_USER_DATA_PATH/hei5enbug-agent-setup/terminals/$ORCA_TERMINAL_HANDLE.json`. Read its `transcript_path`: the
original session's transcript file. The original terminal handle is `$ORCA_TERMINAL_HANDLE`.

## Hand off

Queue one message as [Messaging another session](../../../instructions/cross-repository.md#messaging-another-session) says.
Include these details in the message.

- to run `skill-issue-creator` for one issue;
- the gap in a few lines, the owning file's path inside the plugin, and the case's identifiers from step 1;
- the original session's transcript file, with the instruction to read every user message in it and apply the
  requirement and question rules in the delegate's own session;
- the original terminal handle and the instruction to follow "Report back".

Follow [Handoff for one result](../../../instructions/cross-repository.md#handoff-for-one-result) for the brief's
terminal ownership sentence and the sender's cleanup after the delegate's terminal closes.

Include no secret and no local path other than the transcript file. Once Orca queues the message, tell the user in
one line which workspace's session took the issue and that
its questions appear there, then continue the original task.

The report arrives in this terminal's Orca mailbox, which keeps it only while this terminal is open. When the host
notifies you when a background command ends, run
`orca orchestration check --terminal $ORCA_TERMINAL_HANDLE --wait --types status --timeout-ms 1800000 --json` in the
background. Otherwise, or after it times out, run the same check without `--wait` once before your final reply.
When you receive the report, relay the issue result and the details of any kept worktree to the user.

## Delegate session

Run `skill-issue-creator` from step 2 on, with the transcript file as the source of user messages. Ask the user in this
session. When the workflow ends, follow "Report back".

## In Herdr

Start, message, and report as [Herdr sessions](../../../instructions/herdr-sessions.md) says.

| Orca step | In Herdr |
|---|---|
| The owning repository and its workspace | A clone that holds a manifest naming the plugin: the `cwd` of a live terminal in `hc ls --json`, or a clone this session already knows. When neither gives one, file the issue in this session. |
| The first agent terminal of `<host>` in the workspace | The first terminal in `hc ls --json` whose `agent` is `<host>` and whose `cwd` is in that clone or one of its worktrees |
| The marker's `transcript_path` and the original terminal handle | `transcript_path` and `terminal` from `python3 <Source directory>/scripts/session_app.py` |
| A queued message | A delivered message. When it is not delivered, file the issue in this session. |
| Waiting for the report in the mailbox | Continue working; the report arrives as input |

## Report back

Follow [Handoff for one result](../../../instructions/cross-repository.md#handoff-for-one-result) for cleanup,
report delivery to the original terminal handle, and closing a handoff-owned terminal. Send the issue link or the
reason nothing was filed, along with each kept worktree's name and reason. Leave out the draft.
