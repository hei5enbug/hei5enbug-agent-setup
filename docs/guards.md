# Response language, question dialog, code comment, DataGrip, and public boundary guards

This page explains the guards for response language, question dialogs, code comments, DataGrip queries, and the
public boundary.

## Response language

A language guard, `scripts/language_guard.py`, checks that every reply and every progress update is written in the
response language. Claude Code takes the language from the `language` setting, read from the local project settings,
then the project settings, then the user settings; without one, nothing is enforced. Codex reads
`HEI5ENBUG_RESPONSE_LANGUAGE` and uses Korean when it is unset. Only languages with a distinctive script are checked:
Korean, Japanese, Chinese, Russian, Ukrainian, Greek, Arabic, Hebrew, Thai, and Hindi. For any other language, such as
English or French, the instruction alone applies.

The check ignores code, quotes, and URLs. A text passes when at least 30% of its letters are in the target script, and
very short text always passes. A `Stop` hook asks for a rewrite when a reply fails, at most 3 times per turn. Claude
Code shows that request as `Stop hook feedback`, not as a hook error, and Codex receives it as a continuation prompt.
Delegated child sessions are not checked: a session with `HEI5ENBUG_ASSIGNED_ROLE` or `HEI5ENBUG_PARENT_SESSION` set,
such as a role runner child, returns its answer to the coordinating session, which replies to the user. A `PostToolUse`
hook adds a reminder after a progress update in another language, before the model's next request in the same turn.
Claude Code runs it synchronously; its documentation says a background hook's `additionalContext` reaches Claude on the
next conversation turn. Codex runs it in the background and adds its output to the next model request of the turn. Put text the user asks for in another language in a code block or block quote.

## DataGrip query guard

A `PreToolUse` hook on both hosts and a `PermissionRequest` hook that only `hooks/codex-hooks.json` registers, both
`scripts/datagrip_guard.py`, run
before the DataGrip MCP tool `execute_sql_query`. The guard reads the connection from `.idea/dataSources.xml` in the
DataGrip project that `projectPath` names. PostgreSQL and SQL Server reads on non-production, recognized connections run
without approval, and PostgreSQL reads run inside a read-only transaction with `SET LOCAL statement_timeout = '60s';`. A
production connection needs a recorded plan before a PostgreSQL read and gets lock safeguards on a SQL Server read; see
the [production read rules](approval-guard.md#production-database-reads). With `approval_guard` on, non-destructive
PostgreSQL and SQL Server writes share the session write approval (`write:session`) with all other writes. Unknown
connections, other database types, and text the guard cannot parse use that approval too; a `승인` in a connection name
has no effect of its own. A statement whose code names `delete`, `drop`, or `truncate`, and statements the SQL
classifier treats as destructive, including those led by `DO`, `EXEC`, `EXECUTE`, or `CALL`, ask every time. The code is
the text left after string literals, comments, and quoted or bracketed identifiers are removed, so a `SELECT` that only
mentions `delete` in one of them stays a read. On a non-production PostgreSQL connection (see [production database
reads](approval-guard.md#production-database-reads)), when the `pglast` parser confirms the text, a `DELETE` whose own
statement has a `WHERE`, and a `DO` block whose body parses as PL/pgSQL and has no `DROP`, `TRUNCATE`, `EXECUTE`,
`ALTER`, `GRANT`, `REVOKE`, `CALL`, nested `DO`, `DELETE` without `WHERE`, or risky function call (`set_config` and
`pg_sleep` are allowed there, quoted names included in the check), are session writes instead. SQL Server, which allows
statements without semicolons, and text the parser cannot confirm keep asking every time. SQL Server reads may also
carry `SET NOCOUNT`, `LOCK_TIMEOUT`, `DEADLOCK_PRIORITY`, `TRANSACTION ISOLATION LEVEL READ UNCOMMITTED|READ
COMMITTED|SNAPSHOT`, `ARITHABORT`, `ANSI_NULLS`, `ANSI_WARNINGS`, `ANSI_PADDING`, `QUOTED_IDENTIFIER`,
`CONCAT_NULL_YIELDS_NULL`, `XACT_ABORT`, `STATISTICS IO|TIME`, and `SHOWPLAN_XML|ALL|TEXT` statements. On Codex, a write
opens Codex's native approval window when it is ready, and is denied with a code otherwise; an every-time query is
always denied with a code; see [Approval guard](approval-guard.md#approval-guard). With the toggle off, every write asks
as before. On Claude Code, a query that a kept entry of a started skill declares, on a non-production connection, runs
without a prompt; see [Matching a write or call](approval-guard.md#matching-a-write-or-call). In Codex, trust the hook
in `/hooks`.

Optionally, install the `pglast` parser once:

```bash
uv venv --python 3.12 "${XDG_STATE_HOME:-$HOME/.local/state}/hei5enbug-agent-setup/sql-parser"
uv pip install --python "${XDG_STATE_HOME:-$HOME/.local/state}/hei5enbug-agent-setup/sql-parser/bin/python" pglast==8.4
```

Without it, PostgreSQL falls back to a stricter text check that may ask more often but still never lets a write run
without approval.

## Question dialog guard

The shared Bash `PreToolUse` check can deny a branch deletion before it runs. When a request refers back to
two or more distinct, labeled branch lists, the check blocks deletion from those lists until the user selects
the applicable branches. The lists may share members. The check accepts a dialog choice that identifies the
branches to delete or a free-text answer with exact branch names. A later prompt naming its targets directly
proceeds through the normal checks. The [clarification rule](../instructions/asking-the-user.md#signs-of-multiple-readings)
covers other scope decisions.

In `hooks/hooks.json`, the `PreToolUse` hook runs `scripts/question_guard.py` for `AskUserQuestion` on Claude Code
and `request_user_input` on Codex. It denies the call before the dialog opens when an option label matches a free-form
label such as "Other", "Custom", "Type your own", "직접 입력", "기타", or "직접 작성". The check ignores case, trailing
punctuation, and trailing parenthesized notes such as "(Recommended)". Labels such as "Other files" pass.

The denial tells the agent to remove the option and use the host's free-form row. The question wording and diagram
placement rules are in [Asking the user](../instructions/asking-the-user.md).

On Codex, trust this hook in `/hooks`. The recorded `probe-question-hook` run on Codex CLI 0.171.0 received
`tool_input.questions` and confirmed that a denial stopped the question call.

The same script runs at `Stop` on both hosts. It gives feedback each time the top-level session's reply
holds `?` or `？` at any position, or a sentence that asks the user to decide, unless the latest question tool call in
the turn returned an error. It ignores code, block quotes, link text and targets, bare URLs, words in quotation marks,
and table rows. A sentence asks the user to decide when it uses one of these fixed phrases:

- English: "tell me" or "let me know" followed by which, whether, what, or how; "please" followed by choose, pick,
  decide, select, or confirm whether or which.
- Korean: 골라, 선택해, 정해, 결정해, 승인해, or 답해 followed by 주세요 or 주십시오; an indirect question ending in -지
  followed by 알려, 말씀해, or 확인해 and 주세요 or 주십시오.

An open offer such as "Let me know if you need more." passes. The check does not see a decision requested in other
words, or in another language without a question mark, or a question to the user written only inside quotation marks or
a table row; the rules in [Asking the user](../instructions/asking-the-user.md) still cover these.

The feedback tells the session to ask a required or optional question with the question tool, to resume work if the
conversation already settles it, and to restate or quote text that is not a question for the user.
On Claude Code, the hook returns `additionalContext` with the feedback.
On Codex, it returns `decision: "block"` to request a continuation. The reply may already be visible.

On Codex, the `Stop` hook also blocks a reply without a question when the turn's latest blocking question
returned without the user's answer: an empty, automatic, timed-out, accepted, or queued result, or a partial answer.
It covers a direct `request_user_input` call and one wrapped in a code-mode `exec` cell, including the `wait` call that
returns the cell's output. A wrapped call counts as answered only through Codex's verified answer record, because the
cell's printed output is script text. The feedback names the question ids still unanswered and asks for those again
with `request_user_input`. A user message starts a new turn and ends the wait, and a tool error keeps the existing
one-time question in the final reply. The `PreToolUse` matcher also accepts the `message_user__` names of the question
tools.

## Code comment check

The shared `UserPromptSubmit` hook records the Git baseline and which Python paths already have changes.
The shared `Stop` hook checks the other Python paths changed by the end of the turn. On Claude Code and Codex,
a `Stop` hook can request a continuation by returning `decision: "block"` with a reason.

- In modules with an explicit `__all__`, the check uses that list to identify public names. It flags explanatory
  comments in edited functions and changed blocks, and docstrings in edited functions outside the export list.
  It preserves recognized tool directives.
- For modules without a known export list, the check uses user-facing API references in the README or `docs/`
  from the Git commit at turn start. It skips design and decision sections and leaves docstrings alone when
  the public status is unknown.
- If a function's code changes and another function in the same file loses comments or its docstring without a
  code change, the check names the second function. The user can explicitly request that cleanup.
- New Python tests need their description and phase markers. New public functions need their docstrings.

The check keeps the initial baseline while the agent addresses findings. It can report a partially corrected state
and issues each finding for the same detected state only once. It skips paths already dirty at turn start and
edits no source files. The session checks other tool and rule exceptions and records lasting workaround reasons.

## Public boundary check

A `PreToolUse` hook on `Bash` calls `scripts/public_boundary_hook.py` in every project on both hosts, with the
`approval_guard` option on or off. It loads the scanner from the plugin's `.githooks/` folder and blocks a `git` or
`gh` write before it runs when the text, commits, or tags it would publish contain a home path, a secret shape, an
email address, or a private word. The block reports each finding's kind and location, never the matched value. A
command that has no `git` or `gh` word, a read-only command, and a command aimed at another repository pass with no
output; nothing beyond the standard library loads until a `git` or `gh` word appears.

A repository is protected when an installed plugin declares it public: its root `issue-target.json` has
`"public": true` and a `tracker` of kind `github` with the location `<owner>/<repo>`. Installed plugins are those in
Claude Code's `plugins/installed_plugins.json` under `CLAUDE_CONFIG_DIR` (default `~/.claude`), the newest cached
version of each plugin under `plugins/cache/<marketplace>/<plugin>/<version>` in `CODEX_HOME` (default `~/.codex`),
and the running plugin's own root (`CLAUDE_PLUGIN_ROOT`, or `PLUGIN_ROOT` on Codex). A `gh` write is in scope when
`--repo` or `-R` names a protected repository, or, without it, when `GH_REPO` does (set inline for that command, by an
earlier `export` in the same command, or in the hook's environment), or, without either, when the working directory's
`origin` does. An issue or pull-request URL operand, such as `gh issue comment <url>`, names its own repository, and the
`{owner}` and `{repo}` placeholders of a `gh api` endpoint take `GH_REPO` or the `origin` of the working directory, as
`gh` does. A repository name that carries a host protects only the `github.com` repository: `git.example.com/<owner>/<repo>`
is a different repository. A repository given without a host, and the current repository, take the host that `GH_HOST`
sets, inline, by `export`, or in the hook's environment, and `github.com` otherwise. A `gh` close, reopen, or merge that leaves a comment or message is a write too. Leading `NAME=value` words apply to their own command only. A `git`
commit or tag is in scope when the `origin` of its repository is a protected repository: the checkout of the
working directory, or the git directory that the command sets with `--git-dir`, `GIT_DIR`, or `GIT_WORK_TREE`. A
`git push` is in scope when any destination it reaches is protected: an explicit URL or remote name, resolved through
the remote's push URL, or, without one, the branch's push remote and then `origin`. A push scans every commit reachable
from each ref it sends: HEAD when it names none, and every local branch as well when `push.default=matching` or a
`remote.<name>.push` setting may send more; every branch for `--all`; tags for `--tags`; and HEAD and every branch
for a named ref that does not exist yet. Redirections such as `2>&1` are not refs. It leaves out only the
remote-tracking refs of a configured destination remote that is protected, so a commit an unrelated remote already
holds is still scanned.
Variables in these values, including those in `git -c` settings, are expanded from the command's own assignments, and a
target that cannot be resolved is treated as protected: an unresolved `--repo`, `GH_REPO`, or push destination is
scanned, and an unresolved git directory blocks, as does an unresolved `-C` or `cd` value before a `git` write or a
`gh` write that does not name its repository. The directories that select the repository (`-C`, `--git-dir`, `--work-tree`, `GIT_DIR`, and
`GIT_WORK_TREE`) are not scanned as published text.

A write that reads its body from stdin, such as `--body-file -`, `-F -`, or `git commit -F -`, is scanned with its
source: a heredoc as part of the command, a pipeline's earlier commands, including ones on earlier lines that end with
`|`, with the files that a `cat` or a `<` or `0<` redirect names after wildcard expansion, and `echo` or `printf` text.
Any other command that feeds the pipeline blocks the write, because its output cannot be checked before it runs. A body
or message built with a command substitution is scanned when the substitution is a heredoc, an `echo` or `printf`
with literal text, or a `cat` of named files, and blocks otherwise. An input file that is not a regular file, such as
a named pipe, and a file whose name cannot be resolved also block the write, without waiting on the file. A `gh api`
`-f` or `--raw-field` value is literal text, and only `-F` or `--field` reads an `@file`. The hook also blocks a `git` or `gh` command when its scanner is missing or fails.

The hook blocks these forms because it cannot check what they would publish: an unresolved `cd` or `git -C` directory, a
command substitution other than a heredoc, a literal `echo` or `printf`, or a `cat` of named files, an unresolved stdin
file name, and an input file that is not a regular file. Write the path literally, or pass the body through a heredoc or
a file, instead.

Private words come from the file `HEI5ENBUG_PUBLIC_BOUNDARY_WORDS` names, and from every installed plugin that
declares one in a root file `public-boundary.json`, exactly `{"version": 1, "private_words_file": "<path>"}`. The path
is relative and must stay inside that plugin root; a text word file holds one word or phrase per line, with `#` comment
lines, and a `.json` file holds `words`, optional `patterns`, and optional `allowed_identity_emails`, as
[the declaration](development.md#private-word-list-declaration) describes. An invalid declaration or an unreadable
file is reported as a problem that names the plugin and the reason, never a word, and the write is blocked because it
could not be checked. This repository never holds a list.

When a public write is scanned and no list was found, the hook says so each time. A write that passes prints JSON with
`systemMessage` for the user and `hookSpecificOutput.additionalContext` for the model; a blocked write adds the same
sentence to the error output.

The project hooks in `.claude/settings.json` and `.codex/hooks.json` stay for a session in a checkout of this
repository whose installed plugin is older or missing, so both hooks may run for one call there.
The `skill-issue-creator` skill calls `skills/skill-issue-creator/scripts/scan_draft.py` to scan an issue draft with
the same scanner before it is posted. It also reads the list that the plugin owning the tracker declares, passed as
`--plugin-root`, even when that plugin is not installed.

## Required checks at commit and push

The Bash dispatcher runs `scripts/required_checks_hook.py` before a tool call. The hook reminds the agent to list each
required check before a commit or an allowed push. It denies a push when any selected tip lacks whole-suite evidence
or the hook needs an explicit refspec to resolve the tips locally.

### Whole-suite evidence

From the repository that supplies the pushed refs, use the following commands to record whole-suite evidence.
Replace `<plugin-root>` with the plugin's source directory.

| Action | Command |
| --- | --- |
| Save or replace the whole suite for the repository | `python3 "<plugin-root>/scripts/required_checks.py" suite '<command>' ...` |
| Run one saved command on a clean checkout of the ref's tip | `python3 "<plugin-root>/scripts/required_checks.py" run -- <command> [args...]` |
| Record the user's approval to push a commit with unrelated failures | `python3 "<plugin-root>/scripts/required_checks.py" allow --commit <commit>` |

The evidence store records the repository, commit, command, checkout cleanliness, exit code, and output tail. A
passing clean-tree record covers later pushes of that exact commit. Files marked `assume-unchanged` or present files
marked `skip-worktree` must match the Git index. Absent `skip-worktree` files are skipped, including files outside a
sparse checkout. Approval covers failed clean-tree runs already recorded for the saved suite at the approved commit.
See [whole-suite evidence](../instructions/push-evidence.md) for the suite selection and failure rules.

The table shows when the hook looks for evidence.

| Push target | What the hook checks |
| --- | --- |
| Branch or other ref | It checks the exact source commit even when the destination's local remote-tracking ref points to it. |
| Explicit tag or `--tags` | It checks the exact tagged commit even when a local remote-tracking ref contains it. |
| Automatically followed tag | It checks the exact tagged commit when the tag name is absent from a push destination. It denies the push if it cannot read the destination's tags. |
| Deletion or dry run | It requires no evidence. |
| Matching refs, `--all`, `--mirror`, or an unresolved default | It asks for an explicit refspec. |
| Effective submodule mode `on-demand` or `only` | It asks for separate pushes so it can check each submodule's evidence. |

When the evidence check times out or hits an internal error, it denies the push and gives the evidence command and
a retry step in the reason.

## Orca session start

A `PreToolUse` hook on `Bash` and `EnterWorktree`, `scripts/orca_placement_hook.py`, runs on both hosts. A command that
has no reason to be denied produces no output, and so do text that only mentions these words, malformed input, and a
missing command. The hook also checks the inside of a `$(...)` or backtick command substitution, and in a
here-document body checks only such substitutions. On Codex, trust the hook in `/hooks`.

- **Top-level worktree.** `orca worktree create` with `--no-parent`, or `orca orchestration worker-start` with
  `--worktree new-top-level`, is denied with the parent to use instead, following "Session placement" in
  `instructions/cross-repository.md`. Moving an existing worktree to the top level with `orca worktree set --no-parent`
  stays allowed for a repository with no workspace or an explicit user request. It exists because on 2026-11-06 a
  coordinating session created three worktrees for two tickets with `--no-parent` and no ticket reference, so
  `orca reference find` found none of them and later sessions could not join the group.
- **Parent of another repository.** `orca worktree create`, a `worker-start` that creates a worktree with
  `--worktree new-child`, and `orca worktree set --parent-worktree` are denied when the parent belongs to another
  repository than the worktree, because each worktree sits under its own repository's workspace and a ticket's
  worktrees are tied by reference, name, and Run (`instructions/orca-groups.md`). A `folder:<id>` parent, the Orca
  folder workspace the user names for a ticket, belongs to no repository and is allowed. The hook compares Orca repository
  ids from `id:<repoId>` and `id:<repoId>::<path>` selectors, and Git directories for `path:` selectors; `active` is
  the current worktree, whose repository id it reads once from `orca worktree current`. A name or branch selector, an
  unreadable repository, or an unreadable Orca allows the command.
- **Done with work left.** `orca worktree set --workspace-status completed` is denied when the target worktree, the
  current one or one that a `--worktree` selector names by `id:<repoId>::<path>` or `path:`, has uncommitted changes or
  commits its upstream lacks, and the reason lists what remains. The reason never asks for a comment, because sessions
  write none. A clean worktree, another status, or a target that
  cannot be resolved is allowed.
- **Worktree the host creates.** In an Orca terminal, `EnterWorktree` without a `path` creates a worktree the hooks never
  record, so it is denied with the `git worktree add` command to use. Entering an existing `path`, and any call outside
  Orca, stays allowed.
- **Workspace only for a session.** `orca worktree create` is denied when it shows no need for an Orca workspace: no
  `--agent`, no `HEI5ENBUG_WORKSPACE_FOR=session` (an agent session starts there in a later step) or
  `HEI5ENBUG_WORKSPACE_FOR=user` (the user asked for the workspace) prefix, and no other host (`--host`,
  `--environment`, `--on`, `--pairing-code`, or a `--project` with no `--host`). The reason holds the equivalent
  `git worktree add` command, built from a `path:` or `id:<repoId>::<path>` repository selector, the name, the branch,
  and the base, and the ways to show a need. A command that shows a need passes the first time. A retry that carries
  `--retry-request` or `--retry-launch` passes. Every create command in `instructions/` carries `--agent` or the prefix,
  which `tests/test_orca_placement_hook.py` checks. It exists because on 2026-12-16 four of six child workspaces held
  only a never-used shell: coordinating sessions had created them for worktrees that they or their native subagents
  edited.
- **Reuse before creating.** `scripts/orca_reuse_guard.py`, called by the same hook, denies an `orca worktree create`
  on this machine whose `--name` equals the branch, display name, or folder of an existing linked worktree of the same
  repository, and names that worktree's id to reuse. It also denies an `orca terminal create` that starts no agent in a
  worktree where this session recorded a shell that is open, not kept for the user, and idle at an empty prompt, and
  names that shell. A command routed to another host is not checked, and a failed read allows the command.
  `tests/test_orca_reuse_guard.py` checks both.
- **Recordable creation form.** In an Orca terminal, a command that runs `git worktree add`, with or without `--detach`,
  or `orca worktree create` is denied unless it is one simple command with literal values, as
  `scripts/worktree_creation_form.py` defines for both this hook and the recorder in `scripts/orca_cleanup_state.py`:
  no `cd`, `&&`, `;`, pipe, redirect, variable, or substitution, and for `orca worktree create` also `--json`. A
  `git worktree add` may use `-C`, `-b`, `-B`, `--detach`, `--track`, `--no-track`, `-q`, `-f`, `--lock`, `--reason`,
  `--checkout`, `--no-checkout`, `--guess-remote`, and `--relative-paths`; another option is denied. The destination
  path may not exist, even as an empty folder, because the recorder cannot show that the command created it. The
  recorder keeps a branch as created only when it did not exist before the command, so a `-B` that resets an existing
  branch never lets the cleanup delete that branch. `git worktree add --detach` for a temporary check, as
  `instructions/session-cleanup.md` describes, follows the same form. The dispatcher runs the check for any command that
  holds the word `worktree`. A command outside an Orca terminal is unaffected. On Codex the same hook runs from
  `hooks/hooks.json`, whose `^Bash$` group Codex matches for shell commands.
- **Main clone name.** `orca worktree set --display-name` is denied on a worktree that every `--worktree` selector
  names as a repository's main clone in `orca worktree list`, unless the name is empty or exactly
  `<repository folder> · <current branch>`; `active` and `current` are read from `orca worktree current`. The folder is
  the last component of the clone's path and the branch is the one the record shows. The reason names the allowed
  name and `orca terminal rename` for labeling the session. A selector that names several main clones is allowed only
  when the name fits every one. A clone with no branch allows only the empty name. An unlisted target and an unreadable
  Orca are allowed. It exists because on 2026-11-06 a session pinned a ticket name on its repository's main clone,
  which a written rule already forbade, and because on 2026-11-26 workspaces of different repositories on one branch
  looked alike.
- **Model of the session.** The same four starts are denied when they name no model, or name `claude-fable-5-2`,
  `fable`, or `gpt-6.3-astra` without the approval described under "Reserved CLI models". The denial gives
  the model and effort for each role, as "Session placement" in `instructions/cross-repository.md` sets them, and the
  flags that carry them: `--model` and `--effort` for the three Orca commands and inside a `claude` command, and `-m`
  and `-c model_reasoning_effort="<level>"` inside a `codex` command. The hook skips tool results,
  compaction summaries, and injected context in both hosts' transcripts. The memory and placement denies take precedence when both
  apply. A start that the user types or makes in the Orca window is not a tool call, so the hook never sees it. The
  plugin's role runner and plugin agents are not session starts, and their pinned models stay. It exists because on
  2026-11-17 a session handed an issue to a new Claude Code session with no model, and the host started it on
  `claude-fable-5-2`.
- **Low memory.** The hook checks available memory on the target of an Orca agent session start against
  `session_memory_min_mb`, 2048 MB by default. It covers `orca worktree create` with `--agent`,
  `orca orchestration worker-start`, `orca agent launch`, and `orca terminal create` or `terminal send` that runs
  `claude` or `codex`, including command substitutions. A start command with `--help` or `-h` starts nothing and gets
  neither a memory nor a model check. Placement denials take precedence when both apply.
  Local memory comes from the macOS memory-pressure free percentage times physical memory, or Linux `MemAvailable`;
  an unreadable local reading allows the start. When local memory is low, the hook checks paired environments and
  names those with room, most memory first, and directs the agent to start there without asking: `--on "<name>"` for
  `worker-start`, or `--environment "<name>"` for other commands. It also names the connected machines of a running Herdr core with room and the
  `hc run --bg --on <name>` start. If none reports enough memory, the agent reports
  the blocked task and continues independent work without polling. It checks a paired target's available memory instead of local memory, denying only a readable result
  below the threshold and naming the environment and amount. An unresolved or unreadable target passes; SSH targets
  pass without a memory check. It reads paired targets concurrently, retains finished results, and stops waiting
  0.5 seconds before the hook deadline. Set the option to `0`, `off`, `false`, or `no` to turn the rule off; an
  invalid value uses 2048. On Codex, set `HEI5ENBUG_SESSION_MEMORY_MIN_MB`.

## Orca terminal send

The Bash dispatcher runs `scripts/orca_send_guard.py` before `orca terminal send`:

| Target and text | Decision |
|---|---|
| Terminal command with `--on` | Denies the send and gives the paired-server mail command. |
| Agent terminal, plain text including an Orca wake notice | Denies the send and shows the queue command with the target handle. |
| Agent terminal, host command | Reads the screen once. Denies the send if a dialog is open, the input line holds typed text, or the screen read includes a non-empty `draft`. When a current Claude Code composer record and the screen both show empty input but Orca reports a draft, the denial explains the mismatch. An empty line or a host placeholder alone is allowed. On a local Claude Code terminal, text in the composer, or an Orca draft equal to it, is allowed only when the composer record, written after the process started, shows nothing typed and the hash of that text as the shown suggestion, and a second read of the screen and record agrees. The mod records Tab acceptance and typing as typed text. A record update the host never sends is not detectable, and input can still change between the last check and the terminal receiving the command. The plugin refresh never relies on this allowance: it tells a suggestion from typed text with a one-character probe, and when the record rules out a user stash it sets typed input aside with Ctrl+S, which Claude Code gives back on the command's submit. `orca_send_guard.py classify --terminal <handle>` prints the same reading (`empty`, `suggestion`, `text`, or `unknown`) without typing. |
| Shell, missing agent identity, failed or timed-out target lookup, or failed or timed-out screen read for a host command | Allows the send. |
| Body recognized as shell substitution | Allows the send without reading the expanded body so a safe send can proceed. |

A host command occupies one line. It starts with `/` and a name made of letters, digits, hyphens, or colons, followed
by a space or the end of the line. A path such as `/tmp/work/demo.txt` is plain text. For sending and receiving agent
messages, see [Messaging another session](../instructions/cross-repository.md#messaging-another-session).

After a direct Orca send with a literal terminal and subject returns a held receipt, the status hook reads the
recipient's screen. It leaves the Claude Code recipient's inbox watcher to handle the wake. For a verified idle
local Codex thread, it can queue one check notice per sender session and recipient after confirming the screen
again. The hook supplies the terminal, subject, and observed held status on both hosts. The report gives no
delivery guarantee.

### SQL additions in a worker assignment

For a worker whose assignment supplies `SQL additions:`, the role runner forwards the allowed tables and columns
to the write hook. Claude Code provides `file_path` and edit content in the `Write` and `Edit` inputs.
Codex provides the patch in `tool_input.command` for `apply_patch`. The same check recognizes literal SQL in Bash
redirects to SQL files. It denies additions outside the supplied scope and names them for the coordinator.
Assignments without a machine-readable scope still follow the [reuse check](../instructions/implementation-execution.md#reuse-check).

## Detached commands

In an Orca or Herdr terminal, a Bash command that detaches itself with `nohup`, `setsid`, `disown`, or inline Python that starts
a new session is denied with the way to run it in its own terminal. A detached process reports no end, and nobody closes it.
[Commands in their own terminal](../instructions/terminal-commands.md) holds the rules. Outside both apps it passes.

## Herdr commands and messages

Herdr runs terminals and agents through `hc` and its window through `herdr-app`. The checks read its commands as follows.

| Command | Decision |
|---|---|
| `hc run` or `hc exec` with a command, as separate arguments or as one quoted string, and `herdr-app do` with `argv` | The approval guard and the reserved-model check decide as they do for the inner command. With `--on`, no file or folder of this machine counts as evidence for it. |
| A push that is the whole `hc run` or `hc exec` call | The push evidence check decides as it does for the push itself. A push on another machine is denied, because its checkout and evidence cannot be read here. |
| An option before the program that the guard does not know | Judged like an unreadable shell command. |
| `hc file read`, `hc file write`, `hc file edit` | The path rules of the Read, Write, and Edit tools, also with `--on`. |
| `hc send --force` | Denied: it types into a program that waits for a person. |
| `hc keys` and `herdr-app do terminal.send_key` | Denied when the terminal's program reports a status or its status cannot be read. A key can answer a permission prompt that opens before it arrives. |
| `hc send` inside a command that Herdr runs | Denied: the text arrives without a sender tag. |

Herdr types an agent's message into the recipient's input as `<hc from="...">...</hc>`, so a transcript records it as a
user prompt. Wherever the plugin looks for the user's words, it leaves out everything from the first opening tag to the
last closing tag, because Herdr does not escape a closing tag inside a message. Text outside that range counts as the
user's. With `notes = false` in the herdr-core configuration, messages carry no tag. In a Herdr terminal with that setting,
only an answer in the host's question or permission UI approves a write or a reserved model. A typed refusal still counts.

A command that starts `claude` or `codex` through `hc run`, through `argv` of `herdr-app do`, or through a Herdr template is
checked like an Orca session start. It is denied when it names no model or no effort, when it names Fable or Astra without
approval, when the template's command cannot be read, and when available memory is below `session_memory_min_mb`. Version,
help, and management commands such as `claude plugin validate` pass. In a Herdr terminal, the rules for `git worktree add`
and `EnterWorktree` above apply too. A session in a Herdr terminal gets one more line at its start, which names the terminal
and points to the [Herdr session rules](../instructions/herdr-sessions.md). A child run of the role runner gets neither the
Orca handle nor the Herdr terminal ID.

`scripts/herdr_message.py` sends a message to an agent in Herdr. It reads the recipient's status and screen and sends only
over an empty input line. Herdr holds a send after the last key for `draft_wait` seconds, 60 by default, so the script stops
the send earlier and reads the screen to learn whether the text arrived. It returns an undelivered message with the reason.

A check connects to the core's socket to learn whether a core runs, because an `hc` command would start a stopped one.

## Orca status

For workspace and terminal management, `scripts/orca_status_hook.py` sets workspace names, tracks tab titles, and removes finished child
worktrees the session created. Board status, worktree comments, and unread flags stay under user control. Orca
notifies the user when a session asks a question. The hook
runs only when `ORCA_TERMINAL_HANDLE` or `HC_TERMINAL_ID` is set, never in a subagent or an assigned worker, and any failed read of Orca, Git, or the
transcript lets the event pass. It reads Claude Code transcripts and Codex rollouts, and `hooks/hooks.json` gives both hosts
this hook. A Codex rollout records each tool call as a `function_call` or `custom_tool_call` whose script or argument text
holds the command, so there the hook finds `git commit`, `git checkout`, `git switch`, and `git branch` by their text and
counts every call as a tool use, but counts `orca terminal rename` only when it is the command of the call's `cmd`
string, so a command that merely mentions it, such as `rg "orca terminal rename" instructions`, does not count.

The hook keeps the session's tab title. After a `PostToolUse` of a Bash command whose `orca terminal rename` names this
terminal, as `"$ORCA_TERMINAL_HANDLE"` or its value, and whose `--title` or `--title=` is a literal with no `$` or
backtick, the hook saves the last matching title that a successful JSON response confirms for this terminal.
A failed rename, a response for another terminal, or a title with a shell substitution leaves that title intact. At each `UserPromptSubmit` of a session with a kept
title, the hook adds one context line, `Current Orca tab title: <title>. If this prompt asks about or for work the title
does not name, such as another ticket, pull request, repository, document, or goal, retitle the tab before starting it.
A follow-up, fix, review, merge, or question on the titled work keeps the title, as does one the user set.`, about 300
characters; a session with no kept title gets nothing. The title comes from the tool input, so it works on Codex too. The
state lives in `$XDG_STATE_HOME/hei5enbug-agent-setup/orca-status/<session id>.json`.

The hook checks finished Orca workspaces and Git-only items while the task continues. At each
`PostToolUse` of a Bash command it uses the tool input to record in the state file the
worktrees that `orca worktree create` and `orca orchestration worker-start --worktree
new-child` create, and the agent sessions that `worker-start` and `orca terminal create --command claude` start in a
named worktree; a repository or worktree selector that holds a variable is dropped. The created worktree is the one
non-main worktree of the named repository that `orca worktree list` shows with `lineage.createdAt` inside the command's
run, which is the `duration_ms` of the Claude Code `PostToolUse` input, or the 120 seconds before the event on Codex,
which reports no duration, and that no earlier command of the session claimed; any other count records nothing and
removes nothing. Both hosts provide pre- and post-execution Bash hook events with a shared tool-use ID.
The Bash dispatcher snapshots a literal Git worktree or branch creation before it runs. The status hook
matches its successful post-execution result to the snapshot and confirms the new Git record. The placement
check still governs which commands run in Orca terminals.

At `Stop`, the hook checks for idle workspaces in the repository or ticket group. A merge, push, rebase,
cherry-pick, or pull makes newly recorded Git-only items eligible. A terminal child that reports its finished goal
can request the same checks after `orca_session_exit.py` confirms its exit and locates the starting session's
creation record. The detached run starts outside the worktree. It ends itself and its subprocesses after
`HEI5ENBUG_CLEANUP_RUN_SECONDS` (120 seconds), even when Git or the Orca CLI hangs. A single detached recheck
process waits while there are kept items and retries each item at most once every 30 minutes.
A turn with no newly eligible or due items runs no Git command.

For terminal ownership, the hook uses the successful JSON output of a standalone `orca terminal create` or
`orca worktree create` in the recordable form above. It keeps up to 50 records with the handle, PTY, worktree, and
session IDs. For a worktree create it records the terminal only when the immediate scoped list contains exactly one. A
terminal list counts as complete when `hostScope.omittedHostIds` lacks the host that owns the worktree, whichever other
hosts Orca omits, as on a machine with a paired server; a list that names the owning host, or an owner the record does
not show while the command routes to another environment, stays unreadable and the terminal stays open. `close-first`,
`close-terminal`, and `keep-terminal` print the check that stopped them in one line on standard error and exit with 1. Retry, joined, and
replayed responses supply no ownership record. At turn end the run checks the recorded shells across worktrees,
including main clones. It matches the PTY, checks for an idle prompt and no other process, and honors terminals kept
for the user. It joins wrapped screen rows before checking the prompt. The same checks apply to immediate closure
after reading a command's output.

The never-used check in `scripts/orca_terminal_cleanup.py` requires complete output containing only prompts and a
final screen read with one empty prompt. Powerline and Nerd Font separators U+E0A0 through U+E0D7 can end a prompt
and repeat between its segments. An earlier plain prompt marker or an internal gap of two or more spaces or a tab
makes a line ending in a separator ambiguous. An ambiguous line, earlier command, draft, process, or failed read
keeps the terminal open. Typed input ending in a separator glyph can look like a prompt when no draft or earlier
command reveals it. The first-terminal check for work outside Orca terminals also requires a fresh ownership
record, the original host and PTY, and a single terminal in the new worktree.

The run applies [the cleanup contract](../instructions/orca-worktree-status.md#cleanup-when-the-task-ends).
It uses `scripts/git_content_check.py` to fetch each remote once per repository and check the fetched PR target
or remote default for merged content. In a fork clone, meaning one whose `origin` and `upstream` URLs name different
repositories, the remote is `upstream` and the pull request is looked up there by the fork owner and branch name.
Work only in the fork's default branch fails the content check, and an unreadable `upstream` keeps the item. The
push check still uses the branch's own tracking branch. A pushed branch that still has unmerged work stays.
When the upstream is gone, merged content can still qualify an item. Before closing shells, it checks the workspace's
agents, every Dispatch, and the remaining terminals. A worktree can contain only ignored paths matching
`__pycache__`, `.pytest_cache`, `node_modules`, `build`, `dist`, `.gradle`, and `*.tsbuildinfo`. After closing
eligible shells, it checks processes and listeners and confirms that the checkout and its contents still match.
It checks that no worktree uses the local branch before deleting its ref with the verified commit as the expected
old value. A branch that moved after the content check stays. The matching local branch configuration is removed
after the ref deletion.

The run records removal with the base or commit that holds the work, or records the reason an item stays, in
`<session id>.cleanup.json` beside the status file. A failed or unreadable check keeps the item. The first hook
event after the run returns a `systemMessage` for the user, and the next `UserPromptSubmit` adds those facts
once to the session's context.

The naming check runs at the session's first prompt, after its `orca worktree create`, and at Stop after a turn
that ran `git checkout`, `git switch`, `git commit`, or `git branch`. It uses the registered repository folder and
the workspace branch. In a child worktree it uses a ticket key from the branch when one is present. It replaces
automatic names, fixed names that match the worktree folder, branch, or last branch segment, and stale branch names.
For fixed defaults, the comparison ignores case and treats branch slashes as hyphens. It preserves an existing
ticket suffix, other user-set names, workspaces with no branch, and workspaces with another agent terminal.

The hook records the last workspace and branch it checked. Later prompts do no naming reads. At a relevant Stop,
local Git can confirm the branch is unchanged without calling Orca. Otherwise the hook reads the workspace once.
Naming shares a three-second budget across Orca calls in each event. A failed read leaves the name in place. When a
write fails, the hook returns the exact `orca worktree set --worktree id:<id> --display-name "<name>" --json` command
if it can be quoted as one shell command. The check and write use no model call.

At Stop, the first turn that used a tool gets one tab title reminder if the hook has no recorded title and finds no
rename in the transcript. A turn with no tool use gets none. When a naming write fails at the same Stop, the reminder
carries both commands. The tab title context line and reminders are the model-facing output from these checks.

### In a Herdr terminal

The same hook handles the same events with the same state file, and runs no `orca` command. It reads Herdr through `hc` and
`herdr-app` and differs in these points:

- It records a terminal from a standalone `hc run --bg` with its address, process ID, and creation time, because Herdr can give
  an address to a new terminal. It closes a recorded terminal only when these values still match, its own shell is in front at
  an empty prompt, and the reply did not name it for the user.
- It removes a recorded worktree or branch by the checks above. In place of Orca's terminal list, `hc ls` must show no live
  terminal in the worktree except the session's own idle shells. When `hc ls` cannot be read, the worktree stays.
- It closes an empty Herdr space that this session opened for the removed worktree.
- It asks once for a tab name, `herdr-app do tab.rename`, and only while a Herdr window shows this terminal. It sets no
  workspace name and no board status.
- `orca_session_exit.py` ends the agent after two readings a moment apart show an ended turn and an empty input line, and
  when its transcript shows no pending background work. A finished terminal or the shell prompt confirms the exit.

The layout that `herdr-app ls` prints was read from its documentation on 2026-12-30, not from an open window. The hook skips
the title and the space when it finds no matching tab or space.

## Final report review

`scripts/final_report_hook.py`, a `Stop` hook that only `hooks/claude-hooks.json` registers, keeps the turn going once when a final report that
follows a change was never checked by the text check that `instructions/shared-text.md` requires for a final report. It returns its
reason as `hookSpecificOutput.additionalContext`, which Claude Code shows as `Stop hook feedback`, not as a hook error.
It gives each reason at most once per turn: it finds its own earlier feedback in the current turn of the
transcript instead of skipping every stop where `stop_hook_active` is true. A stop that this hook or another hook
continued is therefore still checked, and a report sent after the requested review is still compared with the reviewed
draft. It continues the turn only when all of these hold:

- The event is the main session: it has no `agent_id`, and neither `HEI5ENBUG_ASSIGNED_ROLE` nor
  `HEI5ENBUG_PARENT_SESSION` is set.
- The current turn has not yet received the same reason.
- `background_tasks` is absent or empty, because work still running means the reply is not a final report.
- The current turn, from the last real user prompt to the end, changed files: an `Edit`, `Write`, `MultiEdit`, or
  `NotebookEdit` call, a Bash `git commit`, or a Bash command that, after its heredoc bodies are removed, writes a file
  through `>`, `>>`, `>|`, `&>`, `tee`, or `sed -i` and `perl -i`. Such a write counts only for a literal path that
  does not start with `$`, `~`, or `&` and is not under `/dev/`, `/tmp/`, `/private/`, or `/var/folders/`. A Bash
  command also counts when it runs `python`, `python3`, `python3.N`, `node`, `ruby`, or `perl`, also after `env` and the
  other wrappers, with code from a heredoc on its stdin or from `-c` or `-e`, and that code, heredoc body included,
  contains a write call such as `write_text(`, `write_bytes(`, `.write(` (not on `stdout` or `stderr`), `open(` with a
  `w`, `a`, or `x` mode, `json.dump(`, `shutil.copy`, `shutil.move`, `os.replace(`, `os.rename(`, `writeFileSync(`,
  `appendFileSync(`, or `File.write(`. The hook does not resolve the path such a script writes. Delegated work counts
  too, because a delegated run's edits are not in the main transcript: an `Agent` or `Task` call whose `subagent_type`,
  compared without case, contains none of `scout`, `review`, `explore`, `plan`, `guide`, or `statusline`, or has no
  `subagent_type`, since the default agent can write; and a Bash command that runs `role_runner.py`, by basename and
  also after `python3`, with `worker`, `implementation`, `designer`, `language`, `writer`, or `agent` as its first
  positional argument.
- The turn ran no `text_review.py review --kind final-report` and no `text_review.py check --kind final-report`, also
  after `python3`, and no Bash result of the turn holds a review result with `"stage": "review"`, `"kind":
  "final-report"`, and a `final_report_sha256` digest, so a review run through a shell variable still counts and
  supplies its digest. A review of another kind, such as a document the turn wrote, and a digest without `"stage":
  "review"` do not count.
- `last_assistant_message` is a report: at least 400 characters after stripping, with a last non-empty line that does not
  end with `?` or `？`.

The reason, at most four sentences, says that this turn changed files and ends with a final report that no text review
checked, names the plugin's `instructions/shared-text.md` section "Independent text review" and the
`text_review.py check --kind final-report <file>` command, asks to fix its findings, asks to review every other text
this turn wrote for other people as that section says with its own `--kind`, and asks to send the report again. A final
report gets no reviewer stage, so the hook still accepts a `review` run but no longer asks for one. The
hook streams the transcript once and starts no subprocess. A missing transcript, a read or parse error, or malformed
input lets the stop pass, and a passing stop prints nothing. It exists because, in an evaluation run
for issue #69, the agent sent its final report without reading the text rules or running the review, and in another it
wrote a document with a Bash heredoc and then sent its report unreviewed.

The hook also continues the turn when it changed files and a passing `text_review.py check --kind final-report` or
`review --kind final-report` printed a `final_report_sha256`, and the SHA-256 of the sent report differs from it, whatever the report's
length; only a message whose last non-empty line ends with `?` or `？` is exempt. Both sides ignore line-ending
differences, trailing spaces, repeated blank lines, and leading or trailing blank lines. The reason says that the report
differs from the draft the last passing review checked and asks to send that text unchanged or to run `check --kind
final-report` again on the changed report. A turn whose reviews never printed a digest is not continued on this rule. It exists because, in another
evaluation run for issue #69, the agent added lines to its final report after the review passed, and the grader found
problems in them. The interpreter-script detection and the any-length mismatch rule exist because two later evaluation
runs for issue #69 edited files only through `python3` heredoc scripts and sent an unreviewed 711-character report, and
sent a 296-character report that differed from the passing draft.

When a final-report check lists existing storage candidates with `--reuse-candidate`, the hook keeps that list
for the turn. It asks for missing reasons even if a later check ran without those arguments.

## Request caps and parallel limit

The request budget hook and the role runner count delegated runs and enforce any parallel limit the user chooses.
The approval state file of the session that received the prompt holds the run and retry budget. Agent launches,
role runner runs, and launches by a role runner child linked through `HEI5ENBUG_PARENT_SESSION` share those counts.
A prompt, and the `Stop` event of the main session, reset it. An automatic continuation gets fresh counts at `Stop`
and keeps the user's parallel choice. While a launch of the request still runs in the background, `Stop` keeps the
counts, and the completion notice that starts the next turn keeps them too, so a retry across those turns still counts. On Codex, trust the hook in `/hooks`.

- **Caps.** `request_run_cap` limits delegated runs, meaning plugin agent launches plus role runner child runs, and
  `request_retry_cap` limits retries, meaning a launch of the same agent type, or a role runner run of the same role,
  after an error or a non-zero exit. A launch that would pass a cap is denied with a message that starts with `Request cap
  reached`, names the cap and the count, says that running work may finish, and says the session must report the request
  as stopped, with what is done and what remains, never as done. A run cap of 10 allows the tenth run and denies the
  eleventh. Two launches at once are admitted one after the other. The defaults, 40 runs and 5 retries, come from
  `config/request-distribution.json`, the distribution of the 30 days before 2026-11-22: 1,967 requests, 304 with a
  delegated run, at most 39 runs and 4 retries in one request, so the run cap is the smallest multiple of ten above 39 and
  the retry cap is 4 plus one. It holds counts only, no session content. `0`, `off`, `false`, or `no` turns a cap off. A
  record with no delegated run would ship both caps as `0`.
- **Memory recommendation.** Each user prompt reports available memory divided by the estimated MiB per run,
  rounded down to at least one run. The estimate is 1536 MiB when the prompt's working directory or its Git top level
  has a Gradle or Maven build file, and 512 MiB otherwise. Set the estimates with `run_memory_mib` and
  `jvm_run_memory_mib` in `config/parallel-limit.json`. Missing or invalid estimates use the shipped values.
  Unknown available memory gives a recommendation of six. On macOS, a pressure warning halves the recommendation,
  down to at least one. Critical pressure or less than 10 percent memory available gives a recommendation of one.
  The prompt also reports CPU capacity, load average, and the host limit for context.
- **Parallel choice.** By default the plugin admits all parallel launches within the run and retry caps. Before
  the first parallel launch, the main session asks once if the planned peak exceeds the memory recommendation
  and the user has given no choice. When the user chooses a number or unlimited runs, the main session records it
  with `python3 scripts/parallel_limit.py choose --session HOST:SESSION --limit <n>` or `--unlimited`. The choice
  applies until the next user prompt. A numeric choice counts concurrent host agents and role runner pairs from
  that request. When all slots are in use, role runner pairs wait for a slot. Host agent launches receive
  `Parallel limit reached` and can start as soon as a running run ends, without another user question.
  Unlimited runs follow the default admission rules.
- **Not enforced.** Spend and elapsed time of a whole request. Neither host documents a hook that reports the spend of a
  request, and the elapsed time is visible only when a tool call happens, so the plugin cannot stop running work at a time
  budget. Codex `PostToolUse` does not say how a `spawn_agent` run ended, so a retry there is counted only when the
  response carries an error. The record is read from Claude Code transcripts and Codex rollouts of this machine, which hold
  launches of subagents only in the main session's file.

## Hook time limits and machine load

Each hook gets half of the timeout its registration declares, counted from when its launcher started. The launcher
records that time in `HEI5ENBUG_HOOK_STARTED_AT` (seconds since the epoch) when the shell can read the clock without a
child process, and a hook without it counts from its own process start. The declared timeouts live once in
`scripts/hook_runtime.py`, and a test compares them with every hooks file. A hook that starts after its deadline does
no work and returns the timeout result at once. A hook that runs out of time stops, discards what it was about to print,
and answers on its own:

- The approval guard on `PreToolUse` and `PermissionRequest`, the Orca placement hook, the agent guard, the DataGrip
  guard, and the question dialog guard return a denial. The reason names the plugin and the hook and tells the agent
  to retry after the load drops or check which sessions are using the machine. The public boundary hooks block with
  exit status 2 and the same text on stderr.
- When a push's changed files hold more than 1 MB and Git will run the scanner's own `pre-push` mode for it, the
  agent hook leaves the commit scan to that `pre-push` run, which has no time limit, and still checks the pushed
  tags. A push with `--no-verify`, or a repository whose hooks path has no such `pre-push` hook, is scanned as before.
- A public boundary timeout while scanning commits for a push reports the commit count and the total size of the
  whole changed files in the scan. The range excludes history already published to the protected remote. A public
  boundary timeout before the scan keeps the machine-busy message.
  - If a source ref does not resolve to a commit yet, the message identifies the ref and explains that the scan
    covers HEAD and every local branch. It tells the agent to create the ref in its own command, then retry the push.
  - Otherwise, the message says the push is too large to check and tells the agent to push the history in smaller
    first-parent batches.
- The required checks hook denies a push when its [evidence check](#whole-suite-evidence) times out.
- Every other hook, including a `Stop` hook that would otherwise continue the turn, exits with status 0 and no output,
  so the agent's work continues.

The Bash `PreToolUse` dispatcher, `scripts/bash_pretool_checks.py`, has a 40-second timeout. It runs the public
boundary, required checks, Orca placement, Orca terminal send, Herdr send, and reserved CLI model checks in that order.
Each runs within half of its declared timeout, or 2.5 seconds for the reserved CLI model check, counted from its own start
except for the first, which counts from the launcher start. The first deny ends the run and is returned with the name
of the check that denied. A check that raises or runs out of its budget uses its own failure or timeout behavior. If
it allows the call, the dispatcher continues with the remaining checks and reports any error as a system message.
The reminder and notice text of the checks that pass is merged into one answer.

- **Reserved CLI models.** Claude Code and Codex send the Bash command in `tool_input.command` and the path to the
  session log in `transcript_path`. The dispatcher checks direct `claude` and `codex` calls that select Fable or Astra with
  `--model`, `-m`, `-c model=`, or `--config model=`. It checks simple shell wrappers, `sh -c` and `bash -c`,
  command substitutions, and substitutions in unquoted here-documents. It allows model names used as data and calls
  that select another model or have no model option. The plugin's `role_runner.py` keeps its own approval checks.
  A direct call or new session requires an explicit user request or verified approval for the model.
  A question about a model grants nothing. A refusal overrides earlier permission until the user allows it again.
  A word counts as a refusal only when it applies to the model, not when it only looks like a negation or applies to
  another part of the task. Choosing the approving option, a short approving answer, or saying that approval was already
  given approves the one model the question asks about and lifts an earlier refusal. An answer with a condition does not.
  A denial after a refusal quotes the sentence that was read as the refusal, as the role runner and the agent guard do.
  A denial gives the
  work routes in `instructions/model-routing.md` and asks for the model, number of runs, and expected cost in
  the host question UI.

The Orca placement hook keeps its own registration for `EnterWorktree`,
and `scripts/hook_python.sh` exits 0 for `orca_status_hook.py` before choosing an interpreter when
`ORCA_TERMINAL_HANDLE` and `HC_TERMINAL_ID` are both unset or empty.

The `orca` and `git` calls of the Orca placement hook have no fixed limit of their own, so a stalled call ends in that
denial. A failure that reaches the agent or the user, such as a non-zero exit, text on stderr, or a denial, names the
plugin and the hook, says what was skipped or blocked, and gives the next step, without a traceback. Malformed or
unrelated input still ends silently. A hook that runs on every tool call or prompt starts no child process and makes no
network call except what its decision needs for that input, such as `orca` only for an `orca` command; the one
background interpreter resolution in [configuration](configuration.md) is the only exception.

On Claude Code, the registrations of the approval guard (`PreToolUse` and `PermissionRequest`), the DataGrip guard, and
the Bash dispatcher that runs the public boundary check set `"onFailure": "block"` (Claude Code 2.1.295 or later). A hook that cannot start, exits with
a code other than 0 or 2, times out, or prints invalid output then blocks the call, or denies the permission request,
instead of letting it run. Every other registration keeps the default, so a reminder, status, language, session, or
`Stop` hook that fails never blocks work. Codex 0.170.0 lists a hook file that sets the field without a warning.

At each user prompt, the `UserPromptSubmit` pass of the approval guard adds one line to the prompt context when the
1-minute load average is at least twice the logical CPU count, available memory is below 10% of physical memory, or
the free space of the volume that holds the working directory is below 10%. The line names each short resource with its
current value and threshold and tells the agent to tell the user before heavy work, such as a build, a full test suite,
or several parallel agents. For CPU or memory the agent names the processes or Orca sessions using most of it, or says
that none stands out, and recommends checking those sessions and waiting until the load drops; for storage it
recommends freeing space, because waiting does not help. The agent does not block or delay light work. The line shows
once per session per crossing: after it shows, no line follows until a prompt finds none of the three conditions, and
the next prompt where one holds shows it again. The counters come from the operating system without a child process
(`os.getloadavg`, `os.cpu_count`, `os.statvfs`, `/proc/meminfo` on Linux, and a `sysctl` read through `ctypes` on
macOS), and a counter that cannot be read counts as no shortage. It exists because, on a machine with a load average of
60 to 69 on 10 logical cores, Codex sessions showed `hook timed out after 5s` before many commands and the timed-out
checks did not apply.
