# Delegation

Rules for handing the issue to a session in the owning plugin's repository. Read this before drafting when
`orca status --json` reports a reachable runtime and this session is not working in that repository. The handoff
sends drafting, the duplicate search, filing, and verification away, so the original session returns to its task.

## Draft with the scout

Apply this trial in the session where the issue will be drafted, after any handoff to the owning repository and
after the requirements in step 2 are settled. Start with the main session's search in step 5. Choose the keyword
sets from the settled gap and run `scripts/search_issues.py`. For a candidate match, read the issue body needed to
decide whether it covers or conflicts with the gap. Collect the owning sources and relevant references named in
steps 4 to 6 as evidence for the scout. Keep the source comparison and the draft for the scout.

Send one frozen packet as a JSON object with these fields:

- `gap` and `owning_paths` from step 1.
- `requirements` with the source user message for each requirement.
- `tracker` with the result of `find_tracker.py`.
- `identifiers` with the case's identifiers from step 1.
- `search_result` with the full JSON object printed by `search_issues.py`, including all queries and their results.
- `sources` with the relevant owning text, content rules, other drafting rules, and tracker read-backs, each
  identified by its file path or issue link.

Use the host's scout route and verification. On [Claude Code](../../../instructions/claude-agents.md#role-runner),
put the packet in the scout assignment, using a temporary file outside the repository for each file the runner
requires. On [Codex](../../../instructions/codex-agents.md#investigation), send the packet as the scout's assignment
without forking the conversation. Keep the packet free of secrets. Keep authenticated tracker access in the main
session. Tell the scout to work only from the packet, with no tool calls.

Ask the scout to compare the rules and read the search result, then apply the drafting rules. Have it return its
role's report with a JSON object containing `draft` (title, tags, and body, or null if blocked), `matches` (issue
number, link, and kind of each match, using `duplicate`, `conflicting`, `closed`, or `related`), and
`undecided_choices` (every Proposal choice still open). A preview of an update may include a draft for an open
duplicate. When supplied evidence is insufficient, the scout states what the main session needs to verify.

The main session handles a duplicate, conflict, or closed match under step 5 and asks about the undecided choices
under step 6 before any write. It incorporates the answers into the draft and checks the requirement mapping.
The main session runs the approval gate, validation, public leak check, tracker writes, read-back, and user preview
under steps 7 to 9. If the scout result is unavailable or cannot be verified, the main session completes the
source comparison and drafting, reusing the search result while it remains current.

## Decide

Take `plugin_name` from the `find_tracker.py` result. The owning repository is the registered repository in
`orca repo list --json` whose clone holds a `.claude-plugin/plugin.json` or `.codex-plugin/plugin.json` naming that
plugin. This session already works in it when the Git root of its working directory holds such a manifest with that name;
then skip this file and continue in this session.

File the issue in this session, and say why in one line, when any of these holds:

- Orca lists no workspace for the owning repository: its clone or one of its worktrees in
  `orca worktree list --repo id:<repoId> --json`.
- `ORCA_TERMINAL_HANDLE` is unset, or the marker in "Original session" has no `transcript_path`.
- The send in "Hand off" is not accepted, or no delegate session becomes idle.

## Find the delegate

`<host>` is `claude` on Claude Code and `codex` on Codex; use only a session of the same host as this one.

1. List the terminals of the workspace and of each of its worktrees with
   `orca terminal list --worktree id:<workspace id> --json`.
2. Take the first terminal of `<host>` that passes all of these:
   - `orca terminal wait --terminal <handle> --for tui-idle --timeout-ms 5000 --json` reports `wait.satisfied`.
   - `orca terminal read --terminal <handle> --screen` shows no open question or approval prompt.
   - Its input line is empty: send `--text x`; when the line then shows only `x`, delete it with `--text $'\x7f'`.
     Otherwise delete the `x`, send nothing to that terminal, and go on to the next one.
3. When none passes, follow [Starting an agent in a terminal](../../../instructions/cross-repository.md#starting-an-agent-in-a-terminal)
   in the owning workspace. Use the model and effort for any other session in
   [Session placement](../../../instructions/cross-repository.md#session-placement). Then run
   `orca terminal wait --terminal <handle> --for tui-idle --timeout-ms 60000 --json`. When `wait.satisfied` is
   still false after one longer wait, file in this session.

Never answer a prompt in another session. The [messaging rules](../../../instructions/cross-repository.md) cover the
send and read flags.

## Original session

The session-start hook records each interactive Orca terminal in
`$ORCA_USER_DATA_PATH/hei5enbug-agent-setup/terminals/$ORCA_TERMINAL_HANDLE.json`. Read its `transcript_path`: the
original session's transcript file. The original terminal handle is `$ORCA_TERMINAL_HANDLE`.

## Hand off

Send one message with `orca terminal send --terminal <handle> --text "<handoff>" --enter --json`. It states:

- to run `skill-issue-creator` for one issue;
- the gap in a few lines, the owning file's path inside the plugin, and the case's identifiers from step 1;
- the original session's transcript file, with the instruction to read every user message in it and apply the
  requirement and question rules in the delegate's own session;
- the original terminal handle and the instruction to follow "Report back".

Follow [Handoff for one result](../../../instructions/cross-repository.md#handoff-for-one-result) for the brief's
terminal ownership sentence and the sender's cleanup after the delegate's terminal closes.

Include no secret and no local path other than the transcript file. The handoff is done when the send reports
`accepted: true`; do not wait for the work. Tell the user in one line which workspace's session took the issue and that
its questions appear there, then continue the original task.

The report arrives in this terminal's Orca mailbox, which keeps it only while this terminal is open. When the host
notifies you when a background command ends, run
`orca orchestration check --terminal $ORCA_TERMINAL_HANDLE --wait --types status --timeout-ms 1800000 --json` in the
background. Otherwise, or after it times out, run the same check without `--wait` once before your final reply.
When you receive the report, relay the issue result and the details of any kept worktree to the user.

## Delegate session

Run `skill-issue-creator` from step 2 on, with the transcript file as the source of user messages. Ask the user in this
session. When the workflow ends, follow "Report back".

## Report back

Follow [Handoff for one result](../../../instructions/cross-repository.md#handoff-for-one-result) for cleanup,
report delivery to the original terminal handle, and closing a handoff-owned terminal. Send the issue link or the
reason nothing was filed, along with each kept worktree's name and reason. Leave out the draft.
