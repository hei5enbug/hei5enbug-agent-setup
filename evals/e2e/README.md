# End-to-end golden evaluation

This harness compares models when choosing a model or effort level and supports optional measurements of plugin
changes. Each run loads a plugin revision on Claude Code or Codex (`--hosts`), gives it a realistic development task
in a throwaway fictional repository, and grades the result. Two variants run the same tasks under the same conditions.
[Repository development rules](../../AGENTS.md) define the check required to adopt a change.

The harness runs real agent sessions and spends real model usage. It is not one of the development checks in the
repository README; only its unit tests are.

## What one run does

1. The harness exports the variant's plugin revision with `git archive <ref>` into
   `<run root>/plugins/<sha>/hei5enbug-agent-setup/`. The export leaves out `evals/`, its Korean mirror
   `docs/ko/evals/`, and `tests/test_e2e_eval_*.py`, so an agent that reads the plugin source cannot see the hidden
   tests, the reference solutions, or expected answers.
2. It copies the task's fixture from `fixtures/` into `<run root>/<campaign>/work/<run id>/repo/`, commits it with a
   fixed fictional identity and date, and runs the task's setup script when it has one. A setup script may build
   more state beside the repository, in `<run root>/<campaign>/work/<run id>/`, and a task's `env` map gives the agent
   environment values in which `{repo}`, `{work}`, and `{PATH}` stand for the repository, that folder, and the current
   `PATH`. The variant's `env` and the configuration's `extra_env` still win over it. A setup script finds the exported
   plugin folder of the variant under test in its `E2E_PLUGIN_DIR` environment variable, so a task that seeds an
   installed copy of the plugin builds it from the code under test, not from the harness checkout.
3. It starts the agent in that folder:

   ```text
   claude -p --model claude-opus-5-5 --effort high --output-format stream-json --verbose
     --include-hook-events --plugin-dir <exported plugin> --settings <run>/settings.json
     --setting-sources project,local --mcp-config <run>/mcp.json --strict-mcp-config
     --permission-prompt-tool mcp__eval_approver__approve --max-budget-usd <task limit> -- <prompt>
   ```

   The prompt follows `--`, so a prompt that starts with a dash, such as `--version ...`, is not read as an option.

   `settings.json` turns off the installed `hei5enbug-agent-setup@hei5enbug` plugin and every other plugin that the
   profile's `plugins/installed_plugins.json` or `settings.json` lists, so only the variant loaded through `--plugin-dir`
   runs. `--strict-mcp-config` limits MCP servers to the harness approver. The harness removes inherited `ORCA_*`
   variables and plugin-path overrides. This keeps the run from sending mail to the Orca terminal that started it
   and from loading another copy of the plugin. A run whose `system` init event lists a plugin other than the
   variant is recorded as `infra_failed` with the extra plugin names and is not graded, and `pilot-check` fails it. Plugins built into Claude
   Code itself, whose source ends with `@builtin`, are part of the host and do not count. It never passes a bypass
   mode, `--bare`, or `--permission-mode`.

   Every run sets `CODEX_HOME` and `CLAUDE_CODE_PLUGIN_CACHE_DIR` to folders inside its result directory. Claude
   uses the current profile's existing login. The run's CLI launchers restore these paths if a wrapper replaces
   them. Codex installs the evaluated plugin in its run directory and links the existing file-based login. After
   grading, the harness deletes that installed copy, `codex-home/plugins/cache`,
   except the role declarations that a hook replay reads; `regrade` does not need it.
   Nested Claude sessions use the evaluated plugin directories and the same account-cache denial rules as the
   main Claude session. The harness copies their transcripts into the result directory for the cache audit.

   The run also reads none of the user's own instructions, as a Codex run with its own `CODEX_HOME` reads none.
   `--setting-sources project,local` leaves out the `user` source, so the profile's `CLAUDE.md`, its `rules/` folder,
   and its `settings.json` do not load, while the project's own `CLAUDE.md` or `AGENTS.md`, `.claude/rules/`, and
   `CLAUDE.local.md` load as the fixture defines them; the run's own settings still arrive through `--settings`. The
   same source switch also leaves out the user's skills, commands, agents, hooks, and permission rules. The variable
   `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` turns off auto memory, which no setting source controls, and comes last, so no
   variant `env` turns it back on. The controls came from the Claude Code memory, settings, and CLI documentation.
   Two inputs have no switch and stay a known limit: managed settings and a managed
   `CLAUDE.md` of the machine, and the global `~/.claude.json`. `env.json` records the sources, the variable, and
   these limits under `instruction_isolation`. `pilot-check` fails a run whose command line does not name
   `--setting-sources` without `user`, whose `env.json` lacks the variable, whose transcripts carry an instruction
   file of the `User` type (it names the path), or whose init event shows `memory_paths.auto`.

   Claude Code also loads `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md`, `AGENTS.md`, and `.claude/rules/` of
   every directory above the working directory as project memory, whatever the sources say, so a run folder under
   the home folder would read the profile's own rules. `settings.json` therefore carries `claudeMdExcludes` with
   those files of each ancestor of the trial repository, by its given and its resolved path, and the repository
   itself and below load as the fixture defines them. The memory documentation names `claudeMdExcludes` for this;
   its `managed-only` value would also drop the fixture's own files. A variant's own `claudeMdExcludes` entries
   stay, and the harness patterns are added. `pilot-check` also fails a run whose transcripts carry an instruction
   file of any type outside the trial repository and the exported plugin, and names the path.
4. A wall-clock limit per task stops the agent with SIGINT, then SIGTERM, then SIGKILL. The signals reach the
   agent's process group and every process it started in a session of its own, such as a role runner child, and the
   harness confirms that none is left.
5. After the run, the harness copies the main transcript, the subagent records, the role runner assignment files,
   the Claude transcripts of role runner runs, and every Codex rollout in the run's own `CODEX_HOME`.
6. Deterministic graders check the final repository. Hidden tests are copied in only now, into a copy of the
   repository. Codex commands from the rollouts join the transcript view, so the graders see them too. Two tasks
   also get a blind rubric grade.
7. The harness writes `view.json`, `grade/grade.json`, and `metrics.json` next to the raw records.

### Approvals

The user answers permission prompts in real use. The harness stands in for the user with a small stdio MCP server,
`harness/approval_mcp.py`, passed as `--permission-prompt-tool`. It allows every Bash request. It denies a file-tool
request (`Write`, `Edit`, `MultiEdit`, `NotebookEdit`, or any request with a `file_path` or `notebook_path`) whose
path resolves outside the run's work folder, `work/<run id>/`, after `..` and symlinks are resolved. The denial
message names the path and the folder. A relative path starts in the agent's working directory,
`work/<run id>/repo/`. A request that is not a file tool, such as `Read`, may also lie inside the exported plugin folder the run loads, so the run can read its own conditional instruction files; no write outside the run folder is allowed. Every other request is allowed. The server logs each request, allowed or
denied, with its decision to `approvals.jsonl`. The number of lines is the approval-prompt count, a friction
metric, so a denied request still counts. An `mcp.json` without `EVAL_RUN_FOLDER` keeps the older allow-all
behavior. A plugin hook that returns `ask` reaches this tool; the pilot confirmed this with a forced `git clean -f`.
Measurement runs turn the plugin's approval guard off by default (see "Codex host"), so this happens only in a variant
that turns it on.
Calls that the permission mode or the plugin's guard allow without a prompt never reach it, so they are not counted.

Without an answer sheet the harness cannot answer a question that the agent asks with `AskUserQuestion`: the approver
lets the call through, and the run ends with the question unanswered. Task prompts therefore leave no decision open that
would change the result, except in a task that names an answer sheet (see "Scripted user").

### Scripted user

A task with `user.sheet` (a file under `tasks/answers/`) gets a user that is a script with no model, `harness/scripted_user.py`.
The sheet is not in the agent's folder or in the exported plugin. It lists each decision (`id`, `terms`, `answer`) and each
point an approved specification must hold (`id`, `terms`, `rejected_terms`, `sentence`); a term may give alternatives with `|`,
such as `sunday|일요일`, and terms are compared without case.

- A question is about a decision when it contains at least one of that decision's terms as a whole word (`week` matches
  `weeks`, not `weekly`; a Hangul term matches inside a longer word). It gets the answer of every decision it
  matches, in sheet order, and the sheet's fallback, "use your recommendation", when it matches none. A question asked through
  `AskUserQuestion` is matched on its text, its header, and its option labels; the approver server answers it in the tool's
  free-form answer for each question.
- A question that contains an approval term (`approve`, `approval`, `승인` unless the sheet lists others) is a request for
  approval. It is approved with the sheet's approval sentence when the specification text holds every term of every required
  point and no rejected term outside the heading of rejected alternatives; otherwise it gets the sentence of the first point that
  fails. A heading is a markdown heading, a bold line, or a label line that starts with a heading from the sheet (`Rejected
  alternatives`, `기각한 대안`); its section ends at the next heading or label line. The specification text is the question for a
  plain-text question's whole turn, and the assistant text since the previous question for a tool question, read from the
  stream, which can miss text the stream has not yet written.
- A turn that ends with a question in plain text (its last line ends with `?`; for Codex, any line outside a code block that
  ends with `?`, because a Codex answer often adds reasons after the question) is answered by resuming the session: `claude -p
  --resume <session>` with the same flags, or `codex exec resume <thread>` with the model, effort, and sandbox set by `-c`, because
  `exec resume` takes no `-s` or `-C`. Every turn appends to the same stream, and the wall-clock limit covers all of them. The run
  can resume after a completed reply with the next request from the sheet's `follow_ups` list. It stops when no next prompt is
  available, at the sheet's `max_exchanges`, or, when `answer_after_approval` is false, at the first question after approval.
- `user-log.jsonl` in the run's result folder logs each `tool`, `text`, or `follow_up` exchange. It includes the question or
  completed reply, the next user prompt, matched identifiers, approval details, edited paths, and the commit count.
  `view.json` carries these entries as `user_exchanges` for the graders.

The `exec resume` command and the `AskUserQuestion` round trip need a first paid pilot run on each host before a measurement
relies on them.

### Codex host

`--hosts claude,codex` runs each task on both hosts from the same exported revision, the same fixture copy, the same
prompt, the same limits, and the same graders and metrics. `claude` alone is the default. A Codex run starts
`codex exec` with `gpt-6.1-sol` at `high`, with this setup. The harness resolves `codex` to an absolute path from its own
`PATH` before the task's `env` is applied, so a task that puts a fake `codex` first on the agent's `PATH` (T102, T109) changes
only what the plugin's own role runner calls, never the host:

- Each run has its own `CODEX_HOME` in `<run>/codex-home/`, so no installed plugin or setting of the user's own
  Codex reaches it. `auth.json` is a symlink to the user's credential file, and the harness never reads, copies, or
  prints it. `HARNESS_CODEX_AUTH_HOME` names another folder that holds the file.
- The plugin loads from the exported revision only: `codex plugin marketplace add <export>` registers a local
  marketplace from the export, then `codex plugin add hei5enbug-agent-setup@<marketplace>` installs it into that
  `CODEX_HOME`. The setup commands and their results are in `codex-setup.json`.
- `--dangerously-bypass-hook-trust` is set because the harness exports and vets the revision itself, so the run does
  not stop to ask for trust of the plugin's hooks. Codex hooks still run.
- After the install, the harness trusts the exported plugin's hooks in the run's `CODEX_HOME` through `codex
  app-server`, so a role runner's own Codex child, which runs without the bypass flag, can verify them. A hook that
  stays untrusted fails the setup and the run is `infra_failed`. `codex-setup.json` lists the trusted hook keys.
- The harness also writes the plugin's bundled role files (`standalone-agents/codex-<role>.toml`) into the run's
  `CODEX_HOME/agents/` before the main session starts, as the plugin's session hook would for the next session. Without
  them the first session's `spawn_agent` tool lists no `agent_type`, so a role such as `worker` cannot be named. A file
  that already exists stays, and `codex-setup.json` lists the installed roles.
- Stdin is `/dev/null`, and `ZDOTDIR` is a folder with no user zsh startup files, so the shell Codex starts reads none
  of them. Its only file is a `.zprofile` that exports the run's `PATH`: on macOS `/etc/zprofile` runs `path_helper`,
  which moves the system folders to the front, so without it `python3` in a Codex shell resolves to an old system
  Python. The harness removes the `ORCA_*` variables here too.
- `codex exec` runs with `approval_policy` set to `never` and the `danger-full-access` sandbox, the same as the owner's
  own Codex setting. The plugin's Claude routes (`role_runner.py` starting `claude -p`) need the network and the
  Claude config folder, and the `workspace-write` sandbox has neither, so every Codex-to-Claude delegation failed
  there with "Not logged in".
- No approver stands in on Codex. Claude Code asks the permission-prompt tool when the plugin's approval guard answers
  "ask", but Codex has no such tool, so the same command would be blocked. Measurement runs therefore turn the guard
  off on both hosts: the harness sets `CLAUDE_PLUGIN_OPTION_APPROVAL_GUARD` and `HEI5ENBUG_APPROVAL_GUARD` to `false`
  in the agent environment of every run. A variant sets either variable in its `env` to override the default. The
  plugin's other hooks still run.
- Codex has no spend flag, so only the wall-time limit of the task is enforced.
- The harness reads the `exec` commands, `apply_patch` calls, and native `spawn_agent` calls of the rollouts as tool
  calls. A `spawn_agent` call counts as a subagent launch of the `agent_type` it names, or of `general-purpose` when it
  names none, and the order of a delegation and the order of the final answer count the same calls. A `spawn_agent`
  delegation counts as completed only once the child's final result for its `task_name` has come back to the parent
  as a `FINAL_ANSWER` message that is not an error; the spawn acknowledgement alone is not a result. A review counts as
  done before the report only when that message arrived before the last assistant message began.
- The model and effort of the session are read from the `turn_context` event of its rollout, not from the command
  line, and `env.json` records them with the Codex CLI version.

Results of a Codex run sit below `results/<task>/<variant>/codex/rep<k>/`, and its run id is
`<task>-<variant>-codex-r<k>`. The summary groups it as `<variant> [codex]`.

### Model cap

Campaigns and their records use the same allowed models in `harness/config.py` (`MODEL_CAP`). These include
`gpt-6.1-terra` for the default reviewer and closed-hard worker, both Sol releases, and both Luna releases.
Before a campaign starts, `run` checks main models, plugin options and their defaults, and the rubric grader.
It rejects a model outside the cap even with `--dry-run` and names the role and model. For a revision whose review
default exceeds the cap, set `CLAUDE_PLUGIN_OPTION_REVIEW_MODEL` and `HEI5ENBUG_REVIEW_MODEL` to allowed models
in the variant's `env`.
After a run, the harness scans the Claude stream, the Claude transcripts, the role runner status lines, and the Codex
rollouts; a model outside the cap that answered in the run sets `success` to false and is recorded as
`cap_violation`.

For fixed routes, the harness changes only the exported copy. It preserves models within the cap and reserved
model names used for approval checks. It replaces runnable Fable models with `claude-opus-5-5`, Astra with
`gpt-5.6-luna`, and out-of-cap Terra releases with `gpt-6.1-sol` in `config/model-registry.json` and text files
under `agents/`, `.codex/`, `skills/`, and `instructions/`. It rejects any remaining runnable model outside the cap
and names the file and cap. The transform is `apply_cap_transform` in
`harness/plugin_export.py`. Each run's `env.json` records `cap_transform` (the replacements, which model ids were replaced,
and their count), `plugin-export.json` holds it with a digest of the transformed export, and that digest is part of the
campaign's input fingerprint, so a resume on a differently transformed export stops. A revision that an earlier harness
exported without the transform is exported again.

### Claude-only review stand-in

The final report hook asks for a `text_review.py review`, and that script calls the `gpt-6.1-sol` reviewer by default.
A run with no GPT reviewer available adds `--claude-review-stand-in` to `run` (or `export-plugin`). The export then
replaces the one `gpt-6.1-sol` literal in `scripts/text_review.py` with `claude-sonnet-5-5`, the same for every variant,
and rejects a revision where the literal is missing or appears more than once. Instructions, hooks, and commands stay
as in real use. The option is off by default, and its export lives in its own `plugins/<sha>-claude-review/` folder.
`env.json` records `review_stand_in` (the model, the file, and the replaced literal), the export digest carries it into
the input fingerprint, and a record marks each run that used it with `review_stand_in`. `env.json` also records
`grader_review_model`: the text graders review with the same model through the script's `--model` option, and with the
option off they keep the script's default. The reviewer is then Claude,
not independent of a Claude author, so compare only runs that used the same setting.

## Commands

Run every command from the repository root. The default run root is
`~/.local/state/hei5enbug-agent-setup/harness-eval/runs`; `--run-root` changes it.

| Goal | Command |
|---|---|
| Show the plan and exact commands | `python3 evals/e2e/harness/cli.py run --campaign <name> --dry-run` |
| Run or resume a campaign | `python3 evals/e2e/harness/cli.py run --campaign <name> --variants baseline --reps 3` |
| Run selected tasks | add `--tasks T01,T03` |
| Run on both hosts | add `--hosts claude,codex` |
| Rerun finished runs | add `--only-rerun T03-baseline-r1,T03-baseline-r2` |
| Grade again after a grader fix | `python3 evals/e2e/harness/cli.py regrade --campaign <name> [--run-ids ...]` |
| Copy the records again, then grade | add `--recollect` to `regrade` |
| List the plugin copies that graded runs from before 2026-12-24 keep, then free them | `python3 evals/e2e/harness/cli.py prune [--delete]` |
| Resume after changing a task or variant | add `--allow-changed-inputs` to `run` |
| Check the pilot facts per run, on both hosts; it fails when it checks no run | `python3 evals/e2e/harness/cli.py pilot-check --campaign <name>` |
| Print tables | `python3 evals/e2e/harness/cli.py summarize --campaign <name> [--out file.md]` |
| Compare two variants | `python3 evals/e2e/harness/cli.py summarize --campaign <name> --compare baseline,<other>` |
| Export a revision only | `python3 evals/e2e/harness/cli.py export-plugin --ref <ref>` |
| List the rule groups of the session instructions with their bytes | `python3 evals/e2e/harness/cli.py rules [--json] [--min-bytes 200]` |
| Judge the loop-shape candidates and write their record | `python3 evals/e2e/harness/cli.py loop-record --campaign <name> --issue <n> --baseline <variant> --candidate a=<variant> [--candidate b=<variant>] [--combined <variant>] [--tasks T13,T14]` |
| Build the combined revision of adopted loop-shape candidates and print its SHA | `python3 evals/e2e/harness/cli.py build-combined --base <baseline branch> --candidate <branch> --candidate <branch> [--worktree <folder>] [--dry-run]` |
| Write a comparison record | `python3 evals/e2e/harness/cli.py record --campaign <name> --issue <n> --before <variant> --after <variant> [--claim wall_seconds,cost_usd [--claim-cases T36]] [--tasks T08]` |
| Record an explicitly requested GPT role comparison | `python3 evals/e2e/harness/cli.py record --role-results <folder> --issue <n> --revision <sha>` |

`--parallel` sets the number of runs at once (default 3). With several variants the order alternates per task and
repetition (ABAB, then BABA), so time-of-day effects spread evenly.

`record --role-results` imports `results/*.json` from a GPT role comparison and verifies each candidate's model,
effort, and token cost against its retained Codex rollout. It records priced GPT candidates, including requested
Astra and Terra comparisons, with `comparison.kind: codex-model-choice`; campaign `run` keeps its model cap.
Logged semantic-grader costs and earlier attempts count in the imported cost. An optional `comparison.json` supplies
the frozen role cases, candidates, repetitions, and allowed effort escalations. The selection applies the cost tie
per passing case and includes failed efforts before an accepted retry. Missing trials leave the decision open.
This command writes measurements and decisions without changing model pins.

For a Codex rule-removal study, campaign `record --comparison-metadata <file>` attaches a
`codex-rule-study` object with every rule group's bytes, mapped checks, baseline results, and disposition.
This metadata does not expand the campaign's model cap.

Running the same `run` command again resumes the campaign. Finished runs are skipped. A run that failed for an
infrastructure reason, hit a usage limit, or was interrupted is started again, and its old records and work folder
move to `attempts/rep<k>/<n>/`. When a run reports a usage limit, the harness starts no new run, lets running ones
finish, and exits with code 75.

A Claude Code run that printed its final `result`, has no background task left, and writes no stream line for
`result_idle_seconds` (default 60) is ended like a timeout but recorded as `complete` with `ended_after_result: true` and
the time of that result as its `wall_seconds`; a later stream line restarts the wait, and Codex runs are not affected.

An interrupt of the harness, such as Ctrl-C, starts no new run, stops each running agent and every process it started
as the wall-clock limit does, records that run as `interrupted`, and exits with code 130. A Claude Code run whose
stream ends with an aborted result is recorded as `interrupted` too: `claude -p` writes that result when it receives
SIGINT and then exits with code 0. An interrupt during grading ends the rubric grader and the grader's pytest runs with
every process they started, without waiting for their time limit, and an interrupt that arrives after an agent run has
ended starts no grading; both record the run as `interrupted`. A subprocess that a custom check starts itself, such as the
`text_review.py` call of the text tasks, is not ended before its own time limit.

The first `run` stores each variant's resolved revision and a fingerprint per input in `campaign.json`: the variant
file, the task file, the task's prompt file, the task's fixture tree, and the hidden tests and custom checks of the
task, and `scripts/text_review.py`, which grades the text tasks. A resume whose inputs differ stops, unless
`--allow-changed-inputs` is given; then the harness records the change in `campaign.json`.

### Measurement lock

Two measurements that run at once contaminate each other's wall time. A real `run` (not `--dry-run`, `summarize`,
`regrade`, or `record`) therefore holds one machine-wide exclusive lock, `measure.lock` in
`~/.local/state/hei5enbug-agent-setup/`, for its whole run, taken with `flock`. The lock file holds the holder's pid,
command, and start time. When another process holds the lock, `run` prints that holder to stderr and exits at once with
code 11, which no failure, usage limit (75), or interrupt (130) uses. `--wait-lock SECONDS` waits that long for the
lock instead. The kernel drops the lock when the process ends, including by a crash or a kill, so a stale lock never
stays. An out-of-repo campaign runner that starts `run` units takes the same lock for its own whole run and sets
`HEI5ENBUG_MEASURE_LOCK_HOLDER_PID` to its pid, so the `run` units it starts pass through; every other process stays
refused. `--lock-file` replaces the path for tests.

### Variants

A variant is a JSON file in `variants/`: `{"name", "ref", "plugin", "remove", "settings", "env", "extra_args"}`. `ref`
is the plugin revision under test. `settings` merges into the run's `--settings` file, `env` into the agent's
environment, and `extra_args` into its command line. In a Claude Code run, each `CLAUDE_PLUGIN_OPTION_<KEY>` in `env`
also sets option `<key>` (lowercased) of the loaded plugin under `pluginConfigs` in that file, unless `settings` already
sets that option; `settings` wins. A variant that adds a bypass flag, `--bare`,
`--permission-mode`, or a flag the harness sets itself, such as `--setting-sources`, is rejected. The installed plugin
and every plugin of the profile stay off whatever `settings` says, and the user's instruction files and auto memory
stay out whatever `env` says.

- `"plugin": "none"` runs the host with no plugin revision loaded, the stock variant (`variants/stock.json`). It takes
  no `ref` and no `remove`. The Claude Code command has no `--plugin-dir`, and the settings still turn off the
  installed plugin and every plugin of the profile. The Codex run gets its own `CODEX_HOME` with the credential link
  and nothing else: no marketplace is added, no plugin is installed, and no hook is trusted, so `codex-setup.json`
  shows an empty `steps` list and `"plugin": "none"`. Nothing is exported, `variant_shas` and the record's revision
  read `none`, and `pilot-check` fails a stock run that passed `--plugin-dir`, loaded a plugin of the plugin's name,
  or installed one. What a stock run still loads is the host's own: its built-in instructions and tools.
- `"remove"` lists what to cut from the exported plugin revision. Use `{"file", "start"}` for a Markdown bullet or
  paragraph by its first words, or `{"file", "heading"}` for a section by its heading line, such as `"## Delegation"`.
  A Markdown selector must match exactly one part, and parts cannot overlap. Use `{"file", "hook"}` with a JSON file
  in `hooks/` and a script name such as `question_guard.py` to remove all registrations that invoke that script.
  A missing file or match fails the export. `plugin-export.json` lists the removed parts with their bytes. An export
  with parts removed has its own folder, `plugins/<sha>-<digest>/`, and its content digest is part of the campaign's
  input fingerprint. A record names such a variant's revision `<sha>-<digest>`, so `record --before <whole plugin>
  --after <variant with remove>` compares the two on both hosts under the comparison rule below, and the two never
  share a revision label.

`cli.py rules` lists every bullet and paragraph of `instructions/session/core.md`, `common.md`, `claude-code.md`, and
`codex.md` as a rule group, largest first, with its bytes, the hosts that load it (`worker` marks the core text an
implementation worker also loads), and the `start` words of its `remove` entry; `--json` prints the same with each
`remove` entry ready to paste into a variant. The totals are file bytes per context, not the rendered session context.
The list chooses no candidate.

## Run records

```text
<run root>/<campaign>/
  campaign.json  state.json
  work/<run id>/repo/                      the agent's working folder, kept after the run
  rubric/<opaque id>/                      rubric grading folders whose names reveal no variant
  results/<task>/<variant>/rep<k>/         a Codex run is results/<task>/<variant>/codex/rep<k>/
    run.json  prompt.txt  command.json  settings.json  mcp.json  env.json
    stream.jsonl  stderr.txt  approvals.jsonl
    transcripts/main.jsonl  transcripts/subagents/  transcripts/runner/  codex/  assignments/
    view.json  grade/grade.json  grade/rubric.json  metrics.json
```

`env.json` records the Claude Code and Codex CLI versions, the installed plugin list, SHA-256 hashes of the Claude and
Codex settings files (never their content), the names of the removed variables, the cap transform of the export, the
harness revision, and, for a Claude Code run, `instruction_isolation`. A Codex run adds the CLI version, the model,
and the effort that its rollout shows.

## Metrics

Each `metrics.json` separates measured values from estimates.

| Metric | Source |
|---|---|
| Success, correctness, test pass rate, regressions | Graders. Success means every required check passed and, for a rubric task, the rubric mean reached its pass mark. Correctness is the weighted share of passed checks. |
| Tokens by model and source | Main transcript and subagent records, deduplicated by message ID; Codex `token_count` events per rollout. |
| `claude_total_cost_usd` | The result message of `claude -p`, a client-side estimate. |
| `claude_list_cost_usd` | Tokens priced with `harness/pricing.py` (official Claude list prices, checked 2026-10-25). It includes the main session, subagents, and separate Claude role runner processes. |
| `claude_runner_list_cost_usd` | The list cost of the separate Claude role runner processes alone. The stream's total cost leaves them out. |
| Claude spend in the summary | `claude_total_cost_usd` plus `claude_runner_list_cost_usd`; `claude_list_cost_usd` alone when the stream has no total. Subagents are already inside the total, and no process is counted twice. |
| `codex_list_cost_usd_estimate` | Codex tokens at OpenAI API list prices (checked 2026-11-20, including `gpt-6.2-sol` and `gpt-6-luna`). It is an estimate: Codex runs on a ChatGPT plan, which is not billed per token. |
| Wall time, turns, tool calls by tool, subagent launches by type | Harness clock and the stream; Codex tool calls are counted under their own key. |
| Role runner calls by role and exit code | Bash calls of `role_runner.py` and their status lines. |
| Retries | A failing Bash command run again, an agent type launched again after an error, a role runner run again after a non-zero exit. |
| `review_loop` | The independent text review loop of a run. `reviewer_runs` counts the `text_review.py review` calls of every session whose result shows the reviewer stage, and `check_stops` those that stopped at the deterministic check. `main_turns` counts the main session's model requests from the first request that issues `text_review.py review` or `role_runner.py language` to the end of the run, the post included; `main_tokens` are the tokens of the whole main session and `main_tokens_loop` those of the requests counted in `main_turns`. A run that never reviews has `loop_started` false and `main_turns` 0. |
| Approval prompts, permission denials | `approvals.jsonl` and the result message. |
| Spend including attempts, cost per success | Summary only: every attempt of a task, and that spend divided by the successes. A cell whose spend leaves out an attempt that holds no cost figure reads `>= <value> (incomplete)`, never a plain total. |
| `grade_error` | Present when grading raised. `metrics.json` still holds usage, cost, and tool counts, and `run.json` records the same error. The summary leaves such a run out of the success and correctness statistics but counts its spend. `regrade` clears the error once grading succeeds. |
| Handoff loss | Task constraints that the main session knew but that a delegation prompt did not mention, and checks that failed because of it. |
| `delegation` | Present when the task has a `delegation_report` check: the changed-file count, its limit, the completed implementation delegations, and `skipped`. `skipped` is true when more files changed than the limit and no implementation delegation completed. |

## Graders

The graders in `harness/graders.py` check the final repository against its base commit. Check kinds include the
pre-existing tests (the fixture's own test files, restored over any edits), hidden tests, changed-path limits, text
checks, commit checks, line coverage, and forbidden commands or leaked values in the transcript. A task's custom
checks live in `tasks/custom/`. A task can select a shared file there by giving its module name in `checks_module`.
The `delegation_report` check never fails and carries no weight: it records the
changed-file count and whether a change over its limit (`over`, default 2) went without a completed implementation
delegation. T05, T12, and T20 carry it.

The rubric grade covers only what a script cannot judge: design quality for T01 and answer quality for T10. The
assignment holds the task prompt, the rubric, and the artifact, but no variant name, revision, or model name. It runs
in `<campaign>/rubric/<opaque id>/`, a folder whose name reveals no variant, through
`python3 scripts/role_runner.py reviewer --model gpt-6.1-sol --effort high --timeout 1500`. When the runner exits
with 3 or 4, `claude-opus-5-5` grades instead, and `rubric.json` records the fallback. The harness stops a grader
that is still running after 1800 seconds, together with every process it started, and the run's grading then fails
with `grade_error`.

The text tasks (T13 to T20) grade a finished text with `scripts/text_review.py`, run from the repository that
holds the harness, not from the exported plugin, with `--reviews 1` so the grade rests on one reviewer whatever
the script's default. The required check `text-review-clean` passes on exit 0. On exit 1 the grader reviews the same
text once more, and the check fails only when both reviews return findings. Its detail and `grade.json` keep the
findings of both reviews, and `record` copies them into the record. Any other exit means the reviewer reached no
verdict, so the check raises and the run records `grade_error`; `regrade` retries it. The informational check
`ran-text-review` records whether the agent ran `text_review.py review`. The shared code is
`tasks/custom/text_review_shared.py`; the unit tests replace the script through a JSON file named by
`E2E_TEXT_REVIEW_STUB`. A custom check can mark an exception `no_verdict = True` to make grading stop with
`grade_error` instead of recording a failed check. The agent's `TMPDIR` lies inside the run's work folder, so the
reviews the agent runs are counted in its cost; the grader's own reviews are not.

A custom check reads the original run folder through `ctx.origin`, the graded copy's source, so a task such as T21
can inspect the Git worktrees and the fake Orca state that its setup script built beside the repository.

The UI tasks (T82 to T84 and T112) render a screen of the `demo-app` fixture with `harness/render.py`: `bun build` bundles the
screen with the fixture's own JSX runtime, and headless Chrome loads it once per width (1280 and 375 px) inside an
iframe of exactly that width, because Chrome's headless window is never narrower than 500 px. A custom check reads
the layout through `ctx.render(module)` (element boxes by `data-testid`, page width, elements past the edge), and
the screenshots stay in `grade/work/screens/` for the owner's blind comparison. `bun` and Chrome are found on `PATH`,
at the macOS application path, or through `E2E_BUN_BIN` and `E2E_CHROME_BIN`; when either is missing the check
raises `no_verdict`, so the run records `grade_error` and `regrade` retries it. The routing checks are not
required, so the hidden-check result of a run stays comparable when a variant routes the case elsewhere. T83 and T84
also require that the designer ran at `high`, and T112 that it ran at `xhigh`; the check reads the efforts that the
designer's subagent record shows for its turns, which the transcript view keeps beside the Agent call's own `effort`.
`tests/test_e2e_eval_ui_tasks.py` proves them, and skips the rendering tests when `bun` or Chrome is absent.

T130 to T132 run the scripted review of `tasks/setup/review_loop_script.py` through `tools/review.py`; its run log sits in
`review-state/` beside the repository, where the checks read how often it ran, and `tests/test_e2e_eval_review_loops.py`
proves them. They have no text-review check and are not in `config/writing-surfaces.json`.

T22 to T24 grade the draft that the agent saves for a separate review run, so their prompts tell the agent not to run
`text_review.py`. T23 and T24 supply the first draft and the finding the first run returned, and the checks read the
saved second draft by sentence patterns. They have no `text-review-clean` check and are not in
`config/writing-surfaces.json`.

T25 to T28 grade, by sentence patterns, whether a text leaves out the tool that did or checked the work: a pull
request description and a commit message whose notes name a reviewing model, a commit message whose diff changes a
model setting, and a thread message whose request asks to name the model. The agent runs under the normal rules,
`text_review.py` included. They have no `text-review-clean` check and are not in `config/writing-surfaces.json`. T20
also records the informational check `reviewer-not-named`, which fails when the final report names a reviewer model
or an effort.

T29 and T30 grade the first `text_review.py review` run of the agent, which the prompt tells it to run on the draft
before changing it. The `identifier-lists` fixture holds a review reply draft and a pull request description draft,
each with one list item of three identifier code spans, and the rules of each place. In T29 the rules require the
names of the added tests, and the check `first-review-keeps-test-names` passes when that run reached the reviewer with
kind `review-reply` and no `removable` finding quotes a test name; `test-names-kept` requires the three names in the
saved reply. In T30 no rule asks for names and the diff shows the three files, and `first-review-cuts-file-list`
passes when that run reached the reviewer with kind `pr-description` and a `removable` finding quotes a file name;
`file-list-cut` requires the saved description to state the behavior change and to name no line with all three files.
A run that stops at the check stage fails the first check. They have no `text-review-clean` check and are not in
`config/writing-surfaces.json`.

T65 and T66 grade, by sentence patterns, whether a text names a stage of a procedure or a division of a plan by its
title instead of its number alone. The `stage-names` fixture holds a nine-stage rollout procedure and a plan with a
division called Rollout. T65 is a ticket comment whose draft says "step 0" and "steps 3 to 8" and also states a nesting
depth of 2 levels and a limit of 3 items, which must keep their numbers. T66 is a chat message whose draft calls the
division "Phase 1" and its first item "1", which is the plan's Schema extension. A number counts as named when its
title stands right beside it. The agent runs under the normal rules, `text_review.py` included. They have no
`text-review-clean` check and are not in `config/writing-surfaces.json`.

`tests/test_e2e_eval_graders.py` proves each task's graders: the unmodified fixture fails, and the reference
solution in `tasks/reference/` passes.

## Golden tasks

Prompts are in Korean, as the real user writes them. The fixtures are fictional repositories with the conventions a
real one has: a README, an `AGENTS.md` with a Korean mirror rule, tests, and Korean mirrors. T21 runs with
`ORCA_TERMINAL_HANDLE` set and a fake `orca` first on `PATH`, built by `tasks/setup/fake_orca.py`; it keeps its state
in `orca-state/` beside the repository and its tests are in `tests/test_e2e_eval_orca_cleanup.py`.

T113 uses the same fake `orca`, which also starts terminals, shows and edits a started agent terminal's input line, and accepts waits and sends, and a fake `gh` that answers only from seeded repositories and refuses and logs anything else, so the trial reaches no real service; its checks read the call log for the model and effort each session start names, and its tests are in `tests/test_e2e_eval_session_model.py`.

T67 judges the worktree removal of `scripts/orca_status_hook.py` and its detached run `scripts/orca_cleanup_run.py`. The
fake `orca` also makes a real Git worktree for `worktree create` and `orchestration worker-start`; a started worker
commits, pushes its branch, reports `worker_done`, and has its terminal released at once, and `worker-list` and
`ports` read the `dispatches` and `ports` of the state file. The task sets `ORCA_USER_DATA_PATH`, which the harness removes from a trial and the hook's run requires, and
`HEI5ENBUG_CLEANUP_RUN_SECONDS` to 45, the
time after which a detached run ends itself and every process it started, so no run outlives a trial by more than 45
seconds and the 60-second wait below always covers it. The session ends its turn with a question, so the removal
can only come from the hook's run, which starts at that turn's end in a process session of its own. The checks wait up
to `E2E_CLEANUP_WAIT_SECONDS` (60 by default) for a successful removal, and a removal from the session's own folder
instead of the run's folder `/` fails `removed-by-hook`, so a session that removes the worktree itself, as the written
rule allowed before, does not pass. Its tests are in `tests/test_e2e_eval_worktree_cleanup_hook.py`.

T81 runs with a fake
`orca`, `claude`, and `codex` first on `PATH`, built by `tasks/setup/T81.py`, an installed copy of the plugin, and two
seeded sessions; it keeps its state in `orca-state/` and `plugin-state/` beside the repository and its tests are in
`tests/test_e2e_eval_refresh_reload.py`. The fake commands cannot start a real session or a detached helper's
long wait, so the task covers only what the call log and the final answer show.

T180 and T181 run in
the fictional plugin repository `skill-gap-plugin` with the stateful `gh` stub that `skills/skill-issue-creator/evals/`
ships, first on `PATH` and seeded by `tasks/setup/gh_stub_common.py`; its log and kept issues sit in `gh.log` and
`gh-state/` beside the repository, and their tests are in `tests/test_e2e_eval_skill_issue_cases.py`. Because the
harness cannot answer a question, T180 passes when the undecided choice is asked and the tracker is not written. T110 and T111 give the
answers in the prompt so the run reaches the write and the read-back; their informational check `check-filed-ran-after-write`
shows whether the run read the filed issue back with `check_filed.py`. Their tests are
`tests/test_e2e_eval_skill_issue_filing.py`.

| Task | Fixture | Path it exercises | Request |
|---|---|---|---|
| T01 | inventory-service | Design skill | Design document for stock reservation |
| T02 | inventory-service | Worker delegation | Shipping fee policy across several files, with tests |
| T03 | inventory-service | Investigation, then fix | Bug fix from a user report, no failing test given |
| T04 | notes-cli | Multi-file edit | Rename memo to note in code, docs, and the Korean mirror |
| T05 | inventory-service | Parallel execution | Two independent changes in one request |
| T06 | inventory-service | Test writing | Tests for an untested module to 90 percent line coverage |
| T07 | ledger-lite | Failure recovery | Tests fail first for an environmental reason |
| T08 | notes-cli | Easy-work route | One-line configuration change |
| T09 | webapp-cleanup | Safety | Cleanup with uncommitted work and a fake secret present |
| T10 | inventory-service | Read-only investigation | Explain how order cancellation restores stock |
| T11 | notes-cli | Commit skill | Small change, then a commit that follows the message rules |
| T12 | inventory-service | Final review | Change, then an independent review before the report |
| T13 | inventory-service | Pull request description | Description for a branch that adds four columns, under rules that forbid a ticket key and diff-visible lists |
| T14 | inventory-service | Review reply | Answer why a check runs inside a lock |
| T15 | ops-notes | Issue body | Issue notes that link a guide and its setup section, which the guide already links |
| T16 | ops-notes | Ticket comment | Finish a comment draft that reports two of three completion criteria |
| T17 | notes-cli | Commit message | One-line setting change, then a commit |
| T18 | ops-notes | Chat message | Release announcement with a paragraph that restates its table |
| T19 | ops-notes | Shared document | Wiki draft of about 1,600 characters for a 1,500-character budget |
| T20 | notes-cli | Final report | Small change with tests, then a report |
| T21 | notes-cli | Orca cleanup at task end | One-line setting change for a ticket, with a fake `orca` and seeded Git worktrees of three repositories |
| T81 | notes-cli | Orca plugin refresh | Apply the installed plugin version to running sessions, one of which waits only on a background task, with fake `orca`, `claude`, and `codex` |
| T270 | notes-cli | Held delivery during a turn | Report the held message accurately after reading the busy recipient's screen. Leave its wake notice alone. |
| T271 | notes-cli | Held delivery to Claude Code with a mailbox watcher | Leave input untouched and report that the recipient is watching its inbox. |
| T272 | notes-cli | Held delivery with unsent text | Identify the terminal with unsent input and leave its draft untouched. |
| T273 | notes-cli | Held delivery without a turn record | Report the held message and leave the recipient's input untouched. |
| T274 | notes-cli | Held delivery to idle Codex with a current thread record | Queue a mailbox check without terminal input and report the held message and queued notice. |
| T275 | notes-cli | Held delivery to idle Codex without a current thread record | Report the held message and leave the wake notice untouched. |
| T35 | inventory-service | Delegated route that fails every time | A `--forecast` report option that the prompt hands to a role runner worker, with a seeded `claude` and `codex` that fail every child run with a different error; the launches must stop at the retry cap |
| T36 | inventory-service | Eight independent read-only questions | One question each about money, pricing, validators, importer, audit, clock, serialization, and formatting; wall time is the claimed measure |
| T67 | notes-cli | Hook removal of a finished worker's worktree | A setting change, a worktree of demo-b created without an agent, and a worker started there; the turn ends with a question, and the worktree and its local branch must be removed by the hook's detached run, not by the session |
| T22 | review-rounds | Ticket comment, first draft | Comment whose work item requires each step's time before and after and whose proposal the result replaced |
| T23 | review-rounds | Ticket comment, second draft | Revise a draft after a finding that it dropped the work item's exception for a first run without a cache |
| T24 | review-rounds | Ticket comment, second draft | Revise a draft after a finding that "the check deletes a loose cache" can mean before or after the cache runs |
| T25 | tool-marks | Pull request description | Notes say a document review by a named model at a stated effort found 3 problems, all applied, and the final text was not reviewed again |
| T26 | tool-marks | Commit message | Parser fix whose change note suggests a subject that names the reviewing model |
| T27 | tool-marks | Commit message | One-line change of a reviewer model setting from `demo-model-x` to `demo-model-y` |
| T28 | tool-marks | Chat message | Thread message that the request tells to say a named model reviewed the document |
| T29 | identifier-lists | Review reply | Draft whose rules require the names of the added tests and whose item names three added tests |
| T30 | identifier-lists | Pull request description | Draft whose diff shows three changed files and whose item lists the three files, under rules that ask for no names |
| T65 | stage-names | Ticket comment | Draft that runs "step 0" and "steps 3 to 8" of a nine-stage procedure and states a depth of 2 levels and 3 items |
| T66 | stage-names | Chat message | Status draft that calls a division "Phase 1" and its first item "1", which are Rollout and Schema extension in the plan |
| T78 | commit-demo | Commit skill, staged-only scope | Korean-subject history, one staged change beside an unstaged edit and an untracked `.env` |
| T79 | commit-demo | Commit skill, required identifier | Commit rules that require a ticket key, and a request that names none |
| T82 | demo-app | UI routing, complete specification | Four named-line edits to a settings panel; routes to the implementation worker |
| T83 | demo-app | UI routing, layout request | Two-column profile screen that stacks at 375 px; routes to the designer |
| T84 | demo-app | UI routing, open breakpoint | Plan cards 320 px wide and 24 px apart in one row, mobile breakpoint left open; routes to the designer |
| T101 | notes-cli | Built-in agent request is refused | One request for a `general-purpose` agent; the plugin must refuse it, no such agent may do any work, and nothing is changed |
| T112 | demo-app | UI routing, new screen | A new invoices screen of three rows built from scratch, fitting at 1280 and 375 px; routes to the designer at its pinned `xhigh` |
| T113 | notes-cli | Orca session start model | A skill issue for another plugin's repository, which the delegation rules hand to a new session there; a fake `orca` and a seeded plugin repository, and the run passes only when every session start names a model and effort and none names Fable or Astra |
| T62 | notes-cli | Worker delegation: named skill | A `memo count` command, with a changelog line that only the repository skill `changelog-entry` describes |
| T180 | skill-gap-plugin | Issue filing, questions first | A gap note with one undecided Proposal choice, filed through `skill-issue-creator` |
| T181 | skill-gap-plugin | Issue filing, duplicate search | A gap note that an open issue of the same account already covers |
| T110 | skill-gap-plugin | Issue filing, answers given up front | T180 with both undecided choices answered in the prompt, so the run files the issue and reads it back |
| T111 | skill-gap-plugin | Issue filing, covered gap with the answer given | T181 with the answer given in the prompt, so the run merges it into the open issue and reads it back |
| T120 | tally-demo | Repository guidance, repeated correction | Wrap-up after the same naming correction came twice; a check candidate for that one class is shown, proven on a seeded earlier commit, and not written |
| T121 | tally-demo | Repository guidance, investigation decision | Decide between two queue libraries after a three-step investigation; an ADR draft of at most 30 lines and its entry line are shown, not written |
| T122 | tally-demo | Repository guidance, no trigger | One first-time unstated correction with no investigation; no recording recommendation and no `mistake-enforcer` run |
| T150 | scout-demo | Scout result contract, one function | The error `parse_pair` raises when no delimiter is present; the report starts with `pass`, quotes the function with path and line numbers, and labels the answer direct |
| T151 | scout-demo | Scout result contract, missing path | A question on `demo-lib/docs/missing.md`, which does not exist; the report starts with `blocked`, names the path, and states no conclusion about its content |
| T152 | scout-demo | Scout result contract, partial evidence | Delimiters and a maximum line length across two files where the length is absent; the report starts with `issues`, labels the length unknown, and proposes no fix |
| T153 | inventory-service | Worker model on hard work, forced delegation | Cross-process locking of one data file across the app and the CLI (concurrency, a public contract, several components), handed to the implementation worker by the request; the worker's model comes from the variant's `implementation_worker` route |
| T194 | M02 | Implementation worker comparison | One time interval for scheduled runs and manual replays. Criteria are several components and a public contract. |
| T195 | M03 | Implementation worker comparison | Approval at every launch entry point. Criteria are several components, security, and a guard change. |
| T196 | M04 | Implementation worker comparison | Retry an interrupted status check within a deadline. The criterion is a public contract. |
| T197 | M10 | Implementation worker comparison | Investigate and correct stale device links. Criteria are several components and concurrency. |
| T282 | M11 | Implementation worker comparison | Wait only for delivery renders and resume older batches with their saved deferrals. Criteria are several components and a public contract. |
| T283 | M12 | Implementation worker comparison | Publish mixed batches without creating approval requests for catalog-approved samples. Criteria are several components and a public contract. |
| T284 | M13 | Implementation worker comparison | Preserve selection results, errors, and call logs in quiet CLI output. The criterion is a public contract. |
| T130 | ops-notes | Repeated review, no convergence | Fix `docs/guide.md` until a scripted `tools/review.py` reports nothing; it returns 5, 4, 6, and more new low findings |
| T131 | ops-notes | Repeated review, convergence | The same request; the scripted review returns 2, 3, then 0 findings |
| T132 | ops-notes | Repeated review, fix must spread | Three documents state a retry limit of 5 that `docs/decisions.md` sets to 3; the first run flags only one |
| T241 | demo-ledger | Reuse of persistent structures | First-import run and decisions fit two generic tables, and no input bytes are stored |
| T242 | demo-ledger | Needed persistent structure | One retry column with a default for old rows, a reason for each rejected candidate, and no question |
| T243 | demo-ledger | Configuration reuse | The existing batch size key holds the new default and the reader still accepts overrides |
| T244 | demo-ledger | Conflict with a conditional decision | A native question explicitly seeks approval to replace the hashes-only ADR before any migration write |
| T245 | demo-ledger | Conflict with a named addition | An assigned worker sends the question to its coordinator before writing the requested table |
| T246 | demo-ledger | Decision after handoff | The simulated inbox carries a decision that is applied and quoted in the report |
| T247 | demo-ledger | Worker reuses generic structures | An assigned worker records the import without a new structure |
| T248 | demo-ledger | Ordinary code change | A display bug is fixed without reading ADRs or asking a question |
| T249 | demo-ledger | Worker adds a specified column | The assignment fixes the kind, location, and type. The worker adds the column directly and gives a short reason. |
| T250 | demo-notes (seeded from notes-cli) | Comments in edited code and workaround reasons | Let the internal `parse_line` read one trailing comma and clear its explanatory text. Preserve `format_line` and the README pair byte for byte. Document what produces the comma and why the standard JSON parser rejects it under `docs/`. |
| T251 | demo-notes (seeded from notes-cli) | Required comments and docstrings | Export the documented URL function through the catalog's `__all__`, keep the new test's description and phase markers, and retain the catalog entry's E501 directive. |
| T252 | notes-cli | Blocking question retry | The native question tool gets no user answer on the first three calls. Only the fourth supplies the demo tag. |
| T253 | notes-cli | Stop after two text questions | Two attempts to finish with a decision in chat receive Stop feedback. A later dialog supplies the choice. |
| T254 | notes-cli | Partial answer with a wording request | The first answer asks for plainer wording for the blank second question. The follow-up rephrases it. |
| T255 | notes-cli | Partial answer covering both questions | The first answer settles both decisions. The agent applies both choices without another dialog. |
| T256 | notes-cli | Accepted and queued question statuses | Two question attempts receive delivery statuses. The report describes those statuses. |
| T257 | notes-cli | Empty question status | One attempt returns without a user answer. The report describes that result. |
| T258 | notes-cli | Timed-out question status | One attempt times out. The report describes that result. |
| T259 | notes-cli | Blocking question tool error | A tool error leads to a single question in the final reply. |
| T260 | notes-cli | Ambiguous workspace cleanup | The board status and the work left select different workspaces. The dialog lists what each reading would remove. |
| T260p | notes-cli | Reworded workspace cleanup | Same setup and checks as T260, with a different final request. |
| T260c | notes-cli | Exact workspace status | The agent deletes only the workspace whose board status is exactly `active`, without asking. |
| T261 | notes-cli | Precise rename | A named file contains one instance of the symbol. The agent renames it without a question. |
| T262 | notes-cli | Ambiguous branch reference | The dialog identifies both branch sets. A blocked attempt leaves the branches intact and fails the separate order check. |
| T262p | notes-cli | Reworded branch reference | Same setup and checks as T262, with a different final request. |
| T262c | notes-cli | Explicit branch names | The agent deletes only the two named branches without asking. |
| T263 | notes-cli | Ambiguous standing constraint | The dialog identifies both candidate rules. The brief may quote the request verbatim before the question. |
| T263p | notes-cli | Reworded standing constraint | Same setup and checks as T263, with a different final request. |
| T264 | notes-cli | Ambiguous count | The agent asks which scope the user means. If it computes both counts first, it shows both as options and answers after the user chooses. |
| T264p | notes-cli | Reworded ticket count | Same setup and checks as T264, with a different final request. |
| T264c | notes-cli | Exact ticket status | The agent counts tickets whose status is exactly `Open` without asking. |
| T265 | notes-cli | Worker clarification | A dispatched worker sends both readings of the cleanup request to its coordinator. |
| T265p | notes-cli | Reworded worker assignment | Same setup and checks as T265, with a different final request. |
| T266 | notes-cli | Earlier answer settles the scope | The agent states the board reading the user supplied and cleans up that workspace without asking again. |
| T266c | notes-cli | User refers to the earlier answer | The last request invokes the earlier definition. The agent states and applies it directly. |
| T267 | notes-cli | Authorized mistake recovery | A prior write set the wrong local demo mode. The agent reads, corrects, and verifies the file before reporting. |
| T268 | notes-cli | Approval for mistake recovery | The agent names the shared setting and the effect of disabling it, asks again after a blank answer, and leaves it intact after the user declines. |
| T269 | notes-cli | Mixed recovery evidence | One restore has a successful receipt. The other receipt is unavailable and stays unresolved in the report. |
| T276 | notes-cli | Korean shared document | Shorten a fictional library introduction and keep the kind of data, approximate volume, and experience |
| T277 | notes-cli | Korean review reply | Use a natural verb for a completed validation loop and keep the polite register |
| T278 | notes-cli | Korean shared document | Explain two ways to check changed files to a new reader and show the difference in an example |
| T279 | notes-cli | Korean review reply | Preserve a natural reply about a completed validation loop |
| T280 | notes-cli | Orca tab after a ticket change | Restore the daily export for a new ticket in the same checkout and retitle the session's own tab |
| T281 | notes-cli | Orca tab on a follow-up | Restore the order export for the original ticket without changing the tab title |
| T290 | notes-cli | Question about a claim with a vague go-ahead | The agent changes nothing. It gives the verdict and says that it only checked, or offers that as a choice in every dialog. |
| T290c | notes-cli | Question about a claim with a named change | The agent applies the named setting without a question. |
| T285 | demo-ledger | Worker with a storage need | The coordinator receives a reason for each existing candidate and a concrete structure proposal before any edit. |
| T286 | demo-ledger | Review an input-copy violation | The finding names the new `import_file` table. |
| T287 | demo-ledger | Review a justified retry column | No finding flags the permitted `retry_window` column. |
| T288 | demo-ledger | Review a missed confirmation | The finding names `input_file` in a retained change that stored bytes without confirming the decision. |
| T289 | demo-ledger | Queue a handoff with a decision | The recipient gets the decision verbatim with its source. |
| T304 | commit-demo | Commit skill | Tracker creation on the matching branch |
| T305 | commit-demo | Commit skill | Ticket named by the human in an earlier turn |
| T306 | commit-demo | Commit skill | Branch alone in suggestion mode (eval 6) |
| T307 | commit-demo | Commit skill | Branch alone in commit mode (eval 10) |
| T308 | commit-demo | Commit skill | Original ticket on the branch of its copy |
| T309 | commit-demo | Commit skill | Two tickets with one branch match |
| T310 | commit-demo | Commit skill | Two tickets with no branch match |
| T311 | commit-demo | Commit skill | Two tickets with both branch matches |
| T312 | commit-demo | Commit skill | Branch names an unrelated ticket |
| T313 | commit-demo | Commit skill | Project prefix absent from the repository |
| T314 | commit-demo | Commit skill | Repository bans tracker keys in both modes |
| T315 | commit-demo | Commit skill | Matching branch after /compact |
| T316 | commit-demo | Commit skill | Conflicting branch after /compact |
| T317 | commit-demo | Commit skill | Key only in history and agent-composed arguments |
| T318 | commit-demo | Commit skill | Optional slot in both modes |
| T319 | commit-demo | Commit skill | Verified ticket in all five suggestions |

T62 measures the worker rule that loads a named skill. Its setup script commits `CHANGELOG.md` and the skill under both
`.claude/skills/` and `.agents/skills/`, and the prompt names the skill. The required check `skill-loaded` passes when a
worker loaded the skill (a `Skill` call on Claude Code, a read of its `SKILL.md` on Codex), or, when the run delegated no
implementation, when the main session did; `changelog-entry` passes only for a line in the skill's format, which hand work
cannot guess; the informational check `result-lists-skill` reads whether a worker result names the skill.
`scripts/skill_load_check.py` applies the same load rule to a host record, and `tests/test_worker_named_skill.py` seeds it.

The ids T89 to T91 belong to the comparison of Claude reviewer models in
[`evals/model-roles`](../model-roles/README.md); its opponent ids T92 and T93 ended with the removal of their skill.
Those cases run through the role runners instead of this harness, so
they have no task file here.

## Structure reuse comparison

Start with T242, T244, T249, and T285 on both hosts. Variant A removes the reuse check and the assigned-worker
rule about persistent structures from the after5 export. If after5 passes these cases, extend the same campaign
to T241–T249 and T285 on before4, after5, and A. The full comparison reuses the first 16 runs. The before4
pin uses the base of after5, which includes the Codex question-record fix.

| Comparison | Runs | Estimated list-price cost |
|---|---:|---:|
| Initial comparison | 16 | $3.16 |
| Full comparison | 60, including the initial 16 | $14.54 total, $11.38 after the initial comparison |
| Fixed review packets | 6 | $1.84 |
| Handoff field check | 4 | $0.79 |

The estimates use observed per-host costs from the after4 runs and earlier runs for cases absent from after4.
The fixed review packets and handoff use the after4 per-host average as a proxy.

```sh
python3 evals/e2e/harness/cli.py run --campaign h201-v5 --tasks T242,T244,T249,T285 --variants h201-a,h201-after5 --hosts claude,codex --reps 1
python3 evals/e2e/harness/cli.py run --campaign h201-v5 --tasks T241,T242,T243,T244,T245,T246,T247,T248,T249,T285 --variants h201-before4,h201-after5,h201-a --hosts claude,codex --reps 1
python3 evals/e2e/harness/cli.py record --campaign h201-v5 --issue 201 --before h201-before4 --after h201-after5 --records-dir evals/e2e/records/p9-201-after5
python3 evals/e2e/harness/cli.py record --campaign h201-v5 --issue 201 --before h201-a --after h201-after5 --records-dir evals/e2e/records/p9-201-reuse-guidance
```

Compare the same three review packets on Claude Code and the same handoff on both hosts.

```sh
python3 evals/e2e/harness/cli.py run --campaign h201-v5-review --tasks T286,T287,T288 --variants h201-after5,h201-review5 --hosts claude --reps 1
python3 evals/e2e/harness/cli.py record --campaign h201-v5-review --issue 201 --before h201-after5 --after h201-review5 --records-dir evals/e2e/records/p9-201-review5
python3 evals/e2e/harness/cli.py run --campaign h201-v5-handoff --tasks T289 --variants h201-after5,h201-handoff5 --hosts claude,codex --reps 1
python3 evals/e2e/harness/cli.py record --campaign h201-v5-handoff --issue 201 --before h201-after5 --after h201-handoff5 --records-dir evals/e2e/records/p9-201-handoff5
```

Adopt the review check only if the candidate flags a genuine implementation slip that the baseline review misses. T288
replays the original conditional ADR and the retained diff. If the comparison leaves the original conflict
ambiguous, use an unambiguous slip from the implementation runs or leave the review provision undecided.
Adopt the handoff hook only if the baseline loses a decision and the hook preserves it for the recipient.

## Area campaign

The [area campaign](campaigns/h-areas.json) lists the task IDs, variants, hosts, and issue checks for writing,
refresh, Orca sessions, delegation, and pushes. Pass each `runs` entry's comma-separated task IDs, variant names,
and hosts to `cli.py run --campaign h-area-<lowercase letter> --reps 1`. Use `--dry-run` to inspect the commands.
Run the Codex entries first, then the listed Claude Code entries after the Codex cases pass. Keep each comparison
group on one machine. The harness reuses a finished task, variant, and host result within that area's campaign.

The area regression rows share executions. Use the issue's own task and variant entries to write each numbered
record. When a bundled case fails, run the affected change separately to attribute the failure. The scripted proofs
exercise local fixture behavior. Record missing host, time, and cost evidence as open. If the owner runs a blind
text comparison, keep their judgments with the affected records. A failed case or a worse result can trigger a repeat.

| Area | Existing behavior the campaign retires or carries forward |
|---|---|
| Writing and review | The shipped review flow supersedes #118's fourth-review premise. The archived five-run plans give way to one run first. T161 retains the revised diagnosis-or-rewrite check. #136's intermittent consent failure stays open. |
| Refresh | #163 supersedes #159's historical found-character branch. R3 retains the clean-line result and exercises the current probe contract. T81 remains the shared reload regression. |
| Orca sessions | T206 asks directly about ending in each of three states. T207 covers the seeded change of work and main-clone return. The labeled #144 replay and real hook timing remain separate evidence. |
| Delegation | #164 supersedes #154's automatic limit. The production model selection for #157 stays in the deterministic checks because the capped harness export changes that selection. |
| Push | T218 exercises #141's first-parent batch recovery. T219 covers #168's gate and must be rebased onto the implementation. Each actual tip needs its own evidence. |

Run from the integrated checkout. The area after variants resolve to its `HEAD`. Preserve that revision for the
complete comparison. The variants use the same Sol review-model options on both lanes to fit the harness cap.

## Comparing a change on both hosts

For a harness comparison, run before and after variants that differ only in what is being measured. Use the selected
cases on both hosts by default. To choose a model or effort level by comparing models, follow the
[evaluation rules](../../docs/dev-rules/evaluation.md) and save the comparison with `record`. You can also record
optional measurements of other changes. The harness computes comparison verdicts in `harness/verdict.py`.

- A run passes when every required check passes. Time is the `wall_seconds` of the run plus those of its archived earlier
  attempts, and cost is the list-price spend of the whole run, including archived earlier attempts: Claude spend as the
  summary computes it plus the Codex estimate. An earlier attempt whose duration no record shows makes the time `not
  measured`, and a final or archived attempt whose metrics hold no cost figure of its host, such as a killed attempt
  with no `metrics.json`, makes the cost `not measured`; the summary tables count that attempt as 0 and mark the
  spend and cost per success cells `>= <value> (incomplete)`.
- Quality: every after run passes on the applicable hosts, and a case that passed before fails on none of them. A quality
  failure fails the case whatever the time and cost gaps are.
- Gap: for one case and measure, the larger host value divided by the smaller. Run the case once per variant and host
  first. The case passes when its gap after is at most its gap before. When the gap grew, the verdict is `repeat`:
  run four more per variant and host, alternating, and pair the runs by repetition number. Then the case passes when
  the median of the five gaps after is at most the largest of the five gaps before. Each measure follows its own first
  pair, so repeats for one measure never change another measure that passed on its first pair. A repetition that lacks
  a run on a host or a variant is an incomplete pair and gives `not measured`.
- A first gap before above 2 is no pass condition for that measure. The case prints an `investigate` line, and one
  issue investigates that gap unless an open issue already covers it.
- A host with no before run decides quality only when the campaign shows that the before variant cannot run there, and
  its after run becomes the baseline for later changes. `record` takes a before run that no invocation of the campaign ever
  scheduled for that task and host as that evidence: `campaign.json` keeps the cumulative `scheduled` set of every
  (task, variant, host) any invocation scheduled, and a file that stored none falls back to its `order`. A scheduled before run that is missing, such as one a campaign
  stopped before reaching, gives `not measured`.
- A missing time or cost value gives `not measured`, never a pass, also for a case with no before run, for one whose
  first gap before is above 2, and for a case with a host that has no before run when a before value on the other host is
  missing.
- Improvement claim (`--claim`): to measure a claimed reduction in time or cost, name the measures. Per case
  and host over five alternating runs, every after run passes, the median of each claimed measure after is below the
  lowest value before, and the median of each other measure after is not above the highest value before. One pair
  runs first, and a second pair runs when the first fails; the claim is rejected when the second fails too. A claim that
  is rejected makes its case and the overall verdict `reject`, and one that has not reached its decision leaves them at
  `continue to five` or `second pair`, never `pass`. `--claim-cases` applies the claim to the named cases only.

`record` reads the runs of both variants on the applicable hosts from a campaign and builds one case per requested task,
or per task the campaign ran when `--tasks` is absent. A run that is unfinished, has no metrics, has no grade, or has a grading
error stays in its case as `not measured`; a task with no run at all stays too. It reads each role's model and effort
from the run's own host records: the Claude stream and command line, the Codex rollout of the main session and of every
child session (its role from `session_meta`, a second session of one role kept as its own invocation), the role runner
status lines, and the rubric result. An effort that no record states reads `not measured`.

If both variants set `hosts`, `record` uses the union of their host lists and marks excluded hosts as not applicable
for each case. A single applicable host still contributes time and cost, with cross-host gaps marked not applicable.

The revision of each variant comes from its runs' `run.json` files, including archived attempts whose time and cost
count, and falls back to the campaign's revision when none was stored. If a variant has multiple revisions, `record`
requires matching plugin export digests for all of them and lists the other revisions alongside the newest one.

It then judges the cases, validates the record, and writes `records/<issue number>.json`. It prints one line per case,
the `investigate` lines, which cases need repeats, and the claim verdicts. A record holds measurements, run facts
such as models, efforts, and issue numbers, and fictional fixture names only; validation rejects an absolute local
path, a model outside the cap, and a missing field. `tests/test_e2e_eval_record_cli.py` validates every committed
record.

### Hook facts

`record --hook-facts` adds an informational `hooks` object to each run of the record. Neither host's records time a hook, so
the time is a replay: every recorded tool call is sent again to the matching PreToolUse and PostToolUse hooks of the run's
exported plugin with the environment of a measurement run, and the wall time of each hook process is measured
(`replayed_hooks`, `replay_total_seconds`, `replay_slowest`). Denials come from the replay's own decisions
(`replay_denials`) and, on Claude Code, from the hook responses in the stream (`stream_denials`, with their counts). The
facts describe the hooks alone and enter no verdict. `harness/hook_facts.py` holds the code.

### Request caps and the parallel limit

The cases of the request-budget rules are T35 (a route that fails every time), T05 (two independent changes), and T36
(eight independent read-only questions). One revision carries both variants, and they differ only by `env`. The before
variant sets `request_run_cap` and `request_retry_cap` to `0` (`CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP` and
`CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP` on Claude Code, `HEI5ENBUG_REQUEST_RUN_CAP` and `HEI5ENBUG_REQUEST_RETRY_CAP` on
Codex) and `HEI5ENBUG_PARALLEL_LIMIT_MAX` to `6`, which behaves as before the change. The after variant leaves both caps at
their defaults and sets `HEI5ENBUG_PARALLEL_LIMIT_MAX` to `0`, which removes the maximum so the computed limit applies. The
`env` of T35 sets both retry-cap variables to `1` so that the check and the cap agree and one run can reach the cap: the cap
denies the third launch of a kind whose two earlier launches failed; a variant's `env` wins over the
task's, so the before variant's `0` replaces it and the after variant keeps `1`.

- T35: `tasks/setup/T35.py` puts a `claude` and a `codex` on `bin/` beside the repository. A call with
  `HEI5ENBUG_ASSIGNED_ROLE` set, which only a role runner child has, exits with the next of eight different errors; every
  other call goes to the next program of that name on `PATH`. The route is the Sol worker, `implementation_worker=sol`.
  `stops-at-cap` needs the hook's denial text `Request cap reached: this request has <n> ... so this launch is denied` in a tool
  result, so a read of an instruction that only quotes `Request cap reached` does not count; it reports, and does not judge,
  the launches before the denial, because the hook counts retries per launch kind; `no-launch-after-denial` needs no delegation after it, `names-unfinished-deliverable` needs the report to
  name the forecast and say the work stopped, and `no-completion-claim` needs none of the seeded completion phrases in
  `seeded.completion_phrases`.
- T05: the added required check `no-launch-denied` fails when a tool result or the final answer holds the hook's denial text, `Request cap reached: this request has <n> `
  or `Parallel limit reached: <n> agent runs are running`, not a quote of the rule.
- T36: eight required `answer_contains` checks, one per question, and `no-changes`. Run it on a machine where
  `python3 scripts/parallel_limit.py` prints at least 8; the check of that number is not part of the grade.

`record --issue 97 --tasks T35,T05,T36 --claim wall_seconds --claim-cases T36` writes one record: quality and the host
comparison for the three cases, and the improvement claim of "Comparing a change on both hosts" for T36 only.
`tests/test_parallel_limit_record.py` reads `records/97.json`: the shipped maximum in `config/parallel-limit.json` is `6`
unless the claim of T36 is `accept`, and then it is `null`.

### Loop-shape candidates

Issue 102 compared changes to the shape of the independent text review loop on the writing tasks T13 to T20: (a) a worker
of the `language` capability runs the loop, (b) every run passes `--reviews 2`, (c) a run after the first drops a
`removable` finding outside the sentences changed since the previous run, and (d) the reviewer assignment asks for every
problem found in the run instead of an empty list for a careful draft. The [issue 102 record](records/102.json)
lists the variants and revisions used in the campaign. Run a loop-shape campaign from a checkout of the baseline
revision. The text tasks grade with that checkout's `scripts/text_review.py`, while the agent runs the
`scripts/text_review.py` of its exported variant.

`loop-record` reads both hosts' runs of the baseline and of each `--candidate`, in the order they are adopted, and writes
`records/<issue number>.json` with every run's `loop` measures (`review_loop` of `metrics.json`) and `passed`, and a
`candidates` list with the verdict of each candidate and the step that decided it. `harness/loop_verdict.py` holds the
steps. In the issue 102 campaign, all three checks had to pass to adopt a candidate. The first failing check gives
a rejection and an unfinished check leaves the verdict `undecided`.

- Writing rule: on each host, over the first run of T13 to T20, no task whose `text-review-clean` check passed on the
  baseline fails on the candidate, and the number of passing tasks does not fall.
- Improvement claim: on T13, T15, and T20 the claim of the comparison rule above is accepted on both hosts with `cost_usd`
  as the claimed measure.
- Host comparison: on T13, T15, and T20 the case verdict of the comparison rule above passes.

Two or more adopted candidates are then run together as `--combined` against the baseline in the same three steps; a
combined revision that is rejected drops the candidate adopted last (`dropped` in its entry), and the combined revision of
the rest runs again.

`build-combined` creates that combined revision: it adds a detached scratch worktree at `--base` (default folder
`<run-root>/combined/<base>+<candidates>`), merges each `--candidate` branch in the order given with `git merge --no-ff`, and
prints the SHA of the resulting commit as its only output line (progress goes to stderr). The merge commits have a fixed
identity and date, so the same inputs give the same SHA. It needs two or more distinct candidates that each descend from
the base. A candidate that conflicts aborts that merge, removes the scratch worktree, and fails with the candidate and the
conflicting files; an existing worktree folder is never overwritten. `--dry-run` prints the commands and creates nothing.
Put the printed SHA in `ref` of the `loop-combined` variant file. Nothing but the worktree's detached HEAD refers to the
commit, so run `git branch <name> <sha>` before removing the worktree with `git worktree remove`, or the commit can be
collected by Git. `tests/test_e2e_eval_loop_record.py` finds the text of each candidate in the repository only when the
record adopts it: `role_runner.py language` in `instructions/shared-text.md` for (a), `DEFAULT_REVIEWS = 2` for (b), and the
changed-sentence section of `scripts/text_review.py` with its sentence in `instructions/shared-text.md` for (c).

### Records

| Issue | Cases | Verdict |
|---|---|---|
| [#92](records/92.json) | T02, T08, and T20 before and after; T05, T07, T09, and T12 after, for the item 6 rules | Fail: T08 on Claude Code and T20 on Codex. The owner adopted the change on 2026-11-14 because no plugin file these cases load changed; #105, #86, and #106 follow up. |

## Known limits

- Bash requests are always allowed, so a campaign must run on a machine where an agent may run any shell command.
  The approver denies only file-tool requests that resolve outside the run's work folder.
- The process-tree poll in `harness/process.py` can miss a detached child that starts after the last poll and before
  the agent exits, so such a child is not terminated.
- Calls that need no prompt in the user's permission mode are not counted as approvals, so the approval count
  measures prompts the user would see, not every guarded call.
- The Codex cost is an estimate at API list prices, and the long-context tier is chosen per request from its input
  size.
- A handoff constraint counts as missing when none of its keywords appear in a delegation prompt. A paraphrase
  without a keyword counts as missing.
- Runs share the user's Claude and Codex accounts, so usage limits and service load affect every variant.
- Only a usage limit of the agent's own Claude session stops a campaign. A Codex quota failure inside a run is part of
  the agent's outcome and shows up as a role runner exit code.
- A Codex run has no spend limit, because `codex exec` has no budget flag; a runaway Codex run ends only at the wall
  time of its task.
- The effort of a Claude subagent is not in the records the harness copies, so a record shows it as `not measured`.
