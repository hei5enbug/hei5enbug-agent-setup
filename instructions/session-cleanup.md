# Session cleanup

The [work efficiency](work-efficiency.md) rules link this file. Read it when the user's requested work is complete,
or the session has no remaining work in its own scope, and the session created files that are not tracked project
content. Also read it before the final report of a finished request, before answering whether the session can end
or recommending that the user end it, and before closing a handoff-owned terminal.

## When to offer file cleanup

Offer once, at the end of the work, only when all of these hold; otherwise ask nothing:

- At least one item qualifies under "What qualifies".
- No background task, child agent, or process still uses an item.
- The session did requested work; it was not only a greeting or a status check, and the request was not aborted.

## What qualifies

Offer only an item this session created and can show it created: its own scratch or temporary folder, or a file or
folder whose creation appears in this session's commands or tool calls. Never offer another session's files, user
files, tracked project files, shared host caches, configuration, or history. Keep task worktrees and their branches
out of this file; [cross-repository work](cross-repository.md) covers removing those. A Git worktree this session
added with `git worktree add --detach` only for a temporary check is this session's item: remove it with
`git -C <repository> worktree remove <path>`, never by deleting its folder, which leaves a stale record. Remove it
without asking when it has no uncommitted change; otherwise list it with its changes and ask.

## Asking

Remove without asking the items whose loss cannot matter: regenerable caches, such as `__pycache__` or
`.pytest_cache`, files in the session's own scratch or temporary folder that no reply presented as a result, and build
output. Build output counts when a build command this session ran created the folder, the same command creates it
again, Git ignores it and tracks nothing in it, and neither the request nor a reply treats the output as a result. A
folder that existed before the session, or whose origin is unclear, is not this session's; leave it. Packaged output,
such as an installer or an app bundle, goes into the question. Name the removed items and the freed size in the
report. For every other item, list it with its path, its size, and why it counts as this session's, such as the
command that created it. Then ask through the host's question tool whether to remove them, following
[asking the user](asking-the-user.md). This question is the approval that irreversible deletion needs. Delete nothing
before the user confirms it, and then only the confirmed items. Only an answer that declines ends the offer: keep
everything and do not repeat it unprompted. When the question tool returned an error, a later question about ending the
session, or the session's own recommendation to end it, reopens an item that is still unanswered, as "Answering whether
the session can end" says.

## Answering whether the session can end

When the user asks whether the session can end, be closed, or be stopped, or the session plans to recommend ending
it or to close its handoff-owned terminal, list its remaining items before answering or sending the report, then
act on each. A remaining item is one of:

- a worktree, folder, or file the session created that this file or "Cleanup when the task ends" in
  [Orca worktree status](orca-worktree-status.md) would remove or offer, including a Git worktree that Orca does not
  list, which is removed when it passes the finished test of that cleanup; and a main clone the session worked in
  that the same cleanup returns to `main`;
- a write that a rule or a skill that ran requires and that has not happened;
- a proposal the session made in this conversation that the user has neither accepted nor declined;
- a process or background task the session started that still runs.

Handle each item:

- When the session can finish it within the approvals it already holds, finish it before answering.
- When it needs the user's decision or an approval, ask about it through the host's question tool, following
  [asking the user](asking-the-user.md), and do not say the session can end.
- When it is a result awaited from another session that still runs, or that has finished and whose result stays
  readable outside this session, such as in that session's tab or on the tracker, it does not block ending; name where
  to read the result.
- When the rules say to report it and leave it, such as a main clone another agent session runs in, name it with the
  reason; it does not block ending.
- When a required write fails because the connected tool lacks the operation, it stays a remaining item until every
  route the plugin offers for that operation has failed, such as `aside-browser-tasks` for a Jira or Confluence
  operation. Hand it to the user only after that, naming each route tried and why it failed.

Lead the reply with the items handled or asked about, not with "yes". Say the session can end only when no other item
remains; with none remaining, say that it can and ask nothing. The recommendation to end after a handoff in
[cross-repository work](cross-repository.md) follows the same check.

- When the user already asked whether the session can end, use the direct answer above. When the terminal belongs
  to the handoff, follow [Handoff for one result](cross-repository.md#handoff-for-one-result) without an offer.
- Before reporting any other finished request, use the remaining-items check above. Ask whether anything else
  remains or whether to end the session only when every step is finished, nothing remains or is awaited, and there
  is no next step to take. Give the report first, then ask in the available host question UI, following
  [asking the user](asking-the-user.md). If the UI is unavailable, put the question at the end of the report.
- If the user names more work, continue with it. If the user chooses to end, stop the agent and leave its terminal
  open. In an Orca or Herdr terminal, run `python3 <plugin-root>/scripts/orca_session_exit.py` once and end the turn.
  The detached helper waits for the turn to finish and the terminal to be idle, sends `/exit` at an empty agent
  prompt, and checks the screen for a shell prompt. In the reply, tell the user to type `/exit` if the agent is
  still open after a minute. If the helper fails to start or the session is outside Orca, tell the user to type
  `/exit` directly.

Before reporting Orca items kept during this cleanup, follow [Recommend cleanup for items left open](orca-worktree-status.md#recommend-cleanup-for-items-left-open).

## Deleting

When a deletion is blocked, such as by a read-only subdirectory, report the block, change permissions only inside the
confirmed item, and delete it again. Afterward confirm that each deleted path is gone and report the freed size.
