# Claude Code agents

The reviewer invocation governed by [independent model validation](independent-model-validation.md) is an
exception to the timing, agent-selection, and worker rules below.

Read [shared model routing](model-routing.md) before dispatching a skill review role or Skill Builder participant,
selecting an independent reviewer, or dispatching for the first time after a main-model or profile switch or session
resume; in the last case, apply its effective-settings checks first. Other dispatches need only this file.

## Built-in subagents

- Never use a built-in subagent, including `general-purpose`, `Explore`, `Plan`, `claude`, or a fork. The
  exceptions are `claude-code-guide` and `statusline-setup`, which have narrow purposes that do not overlap
  `scout` or `worker`. Always name the subagent type, because an omitted type runs `general-purpose`.
- The denial belongs to the plugin's Claude Code mod. It hides `general-purpose`, `Explore`, `Plan`, and `claude`
  from the agent list and denies them, an omitted type (which runs `general-purpose`), and every fork; every
  other type, including a plugin agent or a definition from any user, project, CLI, or managed source, passes.
  When it denies a call, use the plugin agent that fits or work in the main conversation.

## Role runner

Run the scout, researcher, reviewer, and Codex worker roles through the role runner. Write the assignment to a
file, then run this from the session folder, in the background when other work can continue, where
`<Source directory>` is the line in the session context:

```text
python3 <Source directory>/scripts/role_runner.py <scout|researcher|reviewer|worker> --assignment <file> --result <file>
```

It runs the role on its pinned model, effort, and permissions, verifies the host record, and ends with one JSON
line. Never run `cd` before it. Use `--model <id>` for `reviewer`, GPT worker model selection, or the simple design
route in [shared model routing](model-routing.md#keep-role-settings-fixed). Use `--add-dir <dir>` for `worker`, a
writing capability, or a `write` agent. Add `--effort xhigh` only under the effort rule in
[shared model routing](model-routing.md#keep-role-settings-fixed). For several read-only assignments of one target,
repeat `--assignment` and `--result` in one call under the [shared delegation rules](session/common.md#delegation).
The runner prints one status line per pair.
Before a request's first parallel launch or running `choose`, read [parallel runs](implementation-delegation.md#parallel-runs).

Agent mode runs a plugin agent's cross-family fallback, and takes the agent's registry name, or a role an installed
plugin declares, in place of a role:

```text
python3 <Source directory>/scripts/role_runner.py agent --name <name> --fallback --assignment <file> --result <file>
```

Add `--add-dir <dir>` for each directory a `write` agent may edit, and `--mcp` only when the assignment needs MCP tools
or network.

The same command also takes a capability name from the registry in place of a role. `--instructions <file>` then
supplies the role definition. The runner runs the entry that [the capability table](model-routing.md) selects for
`--host claude|codex`. Without `--host`, the default is `codex` when `CODEX_THREAD_ID` is set and `claude` otherwise.
`--fallback` selects the fallback entry. When that entry is not `via: runner`, the runner exits 2, so use the agent
route or the main session instead. `--resume <session_id>` continues a Claude or Codex run from the `evidence.session`
in its status line, with the same model, effort, and sandbox settings.

| Exit | Action |
|---|---|
| 0 | Accept the result file. |
| 2 | Fix the call and run it again. |
| 3 or 4 | Read no result file and use the fallback below. |

| Role | Fallback after exit 3 or 4 |
|---|---|
| `scout` | `hei5enbug-agent-setup:scout` |
| `researcher` | `hei5enbug-agent-setup:scout`, only when public search and fetch tools are available |
| `reviewer` for a skill review role | Use `hei5enbug-agent-setup:reviewer` after a GPT run. After a Claude run, see [Skill workers](claude-agents.md#skill-workers). |
| `reviewer` for independent validation | None. Report that independent validation was not performed. |
| `worker` | Inspect the partial diff, then `hei5enbug-agent-setup:worker` |

When the fallback is unavailable too, continue in the main conversation.

## Run a capability

Look up the capability's entry for `claude` in the [capability table](model-routing.md#capability-pins). The five
capabilities are `investigation`, `implementation`, `design`, `language`, and `review`. The fallback rules in the
Fallback section below apply.

- `via: runner`: run the capability through the role runner above, with `--instructions <file>`.
- `via: agent`: spawn the agent named in the entry's `agent` field. The entry's `pin` names the agent pin it uses; `call` means the entry's model is passed as the Agent call's `model`.
  After a failed run, the next spawn of that agent is denied once, and the denial names the runner fallback command.
- If that route fails, use the capability's fallback entry once, then continue in the main conversation.

## Fallback

Every fallback is the other model family; a fallback that needs the other host's model runs through the role runner, and
one the current host can run in-host uses the named agent. A plugin agent's cross-family fallback runs
`role_runner.py agent --name <name> --fallback`, and a capability fallback with `via: runner` runs
`role_runner.py <capability> --fallback`. Pass `--mcp` only when the assignment needs MCP tools or network. On runner
exit 3 or 4, continue in the main conversation.

## Requested model or effort

The pins stay the default. Use a model or effort other than the pinned one only when the user named it for this
delegated work. It covers that work only; the next delegation without a request returns to the pins.

- Plugin agent: set the Agent call's `model` to the alias of the requested model (`opus`, `sonnet`, `haiku`, or
  `fable`). Pass a requested `effort` on the same call as a `model`. For an effort-only request, pass the alias of the
  role's pinned model together with the effort. That pin is the role's `model` under `claude_agents` in
  `config/model-registry.json` in the source directory (for `worker`, the model of the route under "Implementation"; for
  another plugin's agent, its `.claude-plugin/model-roles.json`). The mod then pins the requested model and effort only when
  the user's own latest prompt names them, and fails a run that answers on another model.
- Role runner: add `--user-requested` with `--model <id>` or `--effort <level>` for the values the user named. It
  lifts the `reviewer`-only and `xhigh` limits for those values only.
- When the requested model or effort cannot run on any route, such as a GPT model for a plugin agent or an effort the
  model or route does not take, report it and ask. Start no fallback.
- Verify the actual model and effort as for a pinned run, against the requested values.

## Investigation

- For bounded investigation that the session delegation rule selects, during planning or execution, run the
  `scout` role. Give each scout one question and one narrow search scope.
- Require file paths, code symbols, and concrete evidence in its results.
- Treat results as leads. Verify critical claims in the main conversation before planning or deciding.
- For bounded public research, use the `investigation` capability's route in the capability table. Its Claude
  fallback is the `scout` agent, which has web search and fetch tools. Otherwise, continue in the main conversation.

## Skill workers

- A skill review role is read-only judgment work, including a review persona, grader, comparator, or analyzer. Run
  the `reviewer` role with `--model` set to the session line "Review model". If a Claude model fails, use
  the GPT fallback from the capability table via `review --fallback` with the same model in `HEI5ENBUG_REVIEW_MODEL`.
- Independent validation, when it is due under independent model validation, runs the `reviewer` role with `--model`
  and effort set to the reviewer that file selects. Pass `--validation` too. The "Review model" line does not apply to it.
- Send a local-evidence research ticket or bounded public research through the `investigation` capability.
  Do not use `scout` for a review role. Private or authenticated remote access, including external tool work such as
  issue trackers and pull request services, goes to the `implementation` capability, and edits go to the capability
  worker a skill names; otherwise keep them in the main conversation.
- For Skill Builder, trial execution and other non-review participants use the host's upper model in its evaluation
  adapter. When a skill asks for a worker that writes trial outputs, run a separate `claude -p` process with the
  model and effort that the skill pins.

## Implementation

Coordinate delegated implementation under [implementation delegation rules](implementation-delegation.md).
This section adds only the Claude Code worker integration.

Use the route in the session line "Implementation worker route". A user request for one route applies to that request only.
Apply the failure column when a worker fails, is unavailable, or stops on a usage limit.

| Route | Worker | On failure |
|---|---|---|
| `auto` | `hei5enbug-agent-setup:worker` with the call model from [Worker model by difficulty](model-routing.md#worker-model-by-difficulty) | Use the [Sol worker](claude-agents.md#sol-worker) with the GPT model for the same difficulty. |
| `claude` | Same Claude model selection as `auto` | Stop the delegation and report the cause. Never run a GPT worker or the Sol runner, or switch to another Claude worker or model. |
| `haiku`, `sonnet`, `opus` | `hei5enbug-agent-setup:worker` with the named model as the call's `model` | Use the [Sol worker](claude-agents.md#sol-worker). |
| `codex`, `sol` | [Codex worker](claude-agents.md#codex-worker) or [Sol worker](claude-agents.md#sol-worker), respectively | Stop the GPT worker, inspect its partial diff, and continue only unfinished work with `hei5enbug-agent-setup:worker` on `sonnet` (`claude-sonnet-5-5`). If work remains after the fallback, continue in the main session. |

`hei5enbug-agent-setup:designer` still takes UI code, visual design, and diagram work, except the kinds the Claude Code
session file assigns to the main session. Never use any other implementation agent.

- The `worker` agent runs at the effort in the session line "Worker agent effort" (`high` by default), on the model
  of the call, or on the route's model when the call passes none. The mod denies a `model` the route does not allow.
- Never pass a per-invocation model to any other plugin agent on an invocation or resume, because that overrides its
  definition, which pins the model and effort that shared model routing lists. The only exception is the user's own
  request under "Requested model or effort", which also applies to `worker`.
- Before assigning a hard design draft, read [Astra use](model-routing.md#astra-use). For other delegated design,
  use the pinned `xhigh` effort for the designer. A per-invocation `effort` on a plugin agent call is allowed only at or below the
  role's pinned effort; never raise it. The mod keeps it for every request of that agent and records it as
  `call_effort`. Check the run against that effort.
- The bullets below apply whenever a plugin agent runs: a runner fallback, the `worker`, and the designer.
- When the session context has the line `hei5enbug-agent-setup mod: role pinning active`, the registered plugin mod's
  `prompt.submit` hook, which adds it to the first prompt of each conversation, confirms role pinning is active. The mod pins each role's model and effort on every subagent
  request, from the registry and from installed plugins' declared `model-roles.json` files. It fails a run whose
  response came from another model or carried no model evidence: the run's later turns are refused, and the mod blocks
  tool calls from a subagent that answered on another model. A failed run's result is replaced by a warning, and the
  next spawn of that role is denied once before later spawns use the primary pin again. The denial gives the runner
  fallback command, except for the `claude` implementation route, where it tells the session to stop and report the
  cause. A run whose Agent call returns an error,
  or whose final turn ends in an error, is marked failed the same way, but its error result is kept.
  Once per session, check only forced-model and effort limits: `CLAUDE_CODE_SUBAGENT_MODEL`,
  `CLAUDE_CODE_SUBAGENT_MODEL_FORCE`, effort overrides such as `CLAUDE_CODE_EFFORT_LEVEL`, and effort caps such as
  `maxEffortLevel` or organization limits, in the environment and every settings file. Read the environment
  variables by name with `printenv <name>...`, never with `env` or a pattern search, which the approval guard asks
  about as a sensitive read. A forced model or a cap below the pinned effort stops plugin-agent delegation. Otherwise send each assignment directly. The mod's pinning
  and blocking are the acceptance evidence, so read no settings or subagent record per delegation.
- Without that line, the launch result does not name the model. Before the first invocation in a run, inspect only
  the non-secret inputs above plus the agent definition and any substitution or fallback warning, and follow the
  readiness-only path in implementation delegation. Claude Code can reload settings during a session, so recheck
  them before every follow-up that carries implementation work.
- Without the mod line, accept the host's subagent record only when it names the invoked definition's pinned model
  and effort. Read it from `projects/<project>/<session-id>/subagents/agent-<agentId>.jsonl` under the Claude config
  directory, `CLAUDE_CONFIG_DIR` or `~/.claude`, where each assistant entry's `model` and `effort` must match.
  Provider-internal reasoning telemetry is not required. A different recorded model, a cap below the pinned effort,
  a contradictory override, or unknown effective precedence is insufficient.
- The host limit is `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`, which counts running subagents but not the main
  session. Use its current value and open slots; never change it.
- A missing plugin worker or a missing subagent record stops the affected delegation. Follow the route's failure column.
  Never change user settings.

## Sol worker

- Write the assignment, with the usual assignment fields, to a file and run
  `python3 <Source directory>/scripts/role_runner.py implementation --fallback --instructions
  <Source directory>/agents/worker.md --assignment <file> --result <file>` from the folder that holds the allowed
  paths. It runs the model that the capability table in shared model routing lists as the Claude Code fallback,
  with write access to that folder. For the `auto` fallback, add `--model` with the choice of
  [Worker model by difficulty](model-routing.md#worker-model-by-difficulty); the `sol` route adds none.
- Add `--add-dir <dir>` only for a directory outside that folder that the task must write. The approval guard asks
  for the session write approval once.

## Codex worker

- Write the assignment to a file and run `role_runner.py worker --host claude --assignment <file> --result <file>`.
  The runner resolves `codex_worker_model` and `codex_worker_effort`. With `auto` (the default), pass `--model`
  with the choice from [Worker model by difficulty](model-routing.md#worker-model-by-difficulty). The runner stops
  with a usage error if the choice is missing. With a fixed GPT model, omit `--model`.
- Add `--add-dir <dir>` only for a directory outside the session folder that the task must write. The plugin mod
  asks once per session.
