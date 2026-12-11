# Model routing

This file defines shared routing; host agent rules own its loading trigger and explain how to run and verify
each role. It does not change the selected main model or effort.

## Route by purpose and output

Classify a delegated task by both its purpose and where its output will go.

| Work | Route |
|---|---|
| Main-owned work | Follow [session ownership rules](session/common.md). |
| Implementation that edits the actual repository or skill | Follow the host's implementation execution rules and pinned implementation role. |
| UI code, visual design, diagrams or images, or technical design drafting | Use the `design` capability, except the kinds the host session file assigns to the main session. |
| Implementation that edits the actual repository or skill, or external tool work such as issue trackers and pull request services | Use the `implementation` capability. |
| Bounded local evidence gathering | Use the host's scout role when delegation is authorized and worthwhile. |
| Exploration of an open or under-defined problem | Follow [the advisor route](model-routing.md#advisor). |
| Public, read-only research | Use the `investigation` capability only when its public tools are available and its pinned settings are verified. Otherwise, continue in the main session. |
| Skill review role (review persona, grader, comparator, analyzer) | Use the reviewer route in the table below. |
| Skill Builder trial execution and other non-review participants | Use the host's upper model from the Skill Builder adapter below. |
| Disposable trial output | Keep it in the evaluation workspace. Do not treat it as accepted implementation. |

Public research gathers claims, public URLs or file locations, supporting evidence, contradictions, and gaps. It
does not make planning, architecture, or acceptance decisions. Existing service-access rules still apply.

## Keep role settings fixed

GPT Luna is explicitly pinned to `gpt-6-luna` with `high` or `xhigh` only; never select another Luna release.
An entry with `max_effort` starts at its `effort`, the lower bound. Raise it to `max_effort`, with the runner's
`--effort` or a Codex spawn's effort, only when the assignment spans several components or touches a public
contract, security, concurrency, parsing, or a hook or guard, or when a result at the lower effort was rejected.
Entries without `max_effort`, including Claude Code plugin agents, keep their pinned effort. Delegated work for which
the user names a model or effort is the exception, under the host agent rules in
[Claude Code agents](claude-agents.md#requested-model-or-effort) and
[Codex agents](codex-agents.md#requested-model-or-effort). The worker settings
are the user's explicit choice among the allowed values, never a runtime substitution. If the host cannot verify
these settings, stop that delegation and use the named cross-family fallback or the main session. Automatic
newest-release refresh excludes this user-selected pin.

Use these production settings unless a separately approved comparison qualifies for a scoped change:

| Role | Codex | Claude Code |
|---|---|---|
| Local scout | `gpt-6-luna`, `high` (up to `xhigh`) | `role_runner.py scout` with `gpt-6-luna`, `high` (up to `xhigh`), read-only; fallback `scout` with `claude-sonnet-5-5`, `medium` |
| Implementation worker | [Worker model by difficulty](model-routing.md#worker-model-by-difficulty) | [Worker model by difficulty](model-routing.md#worker-model-by-difficulty) |
| Public researcher | `role_runner.py researcher` with `gpt-6-luna`, `high` (up to `xhigh`), web search | `role_runner.py researcher` with `gpt-6-luna`, `high` (up to `xhigh`), web search; fallback `scout` with `claude-sonnet-5-5`, `medium`, which has web search and fetch tools |
| Designer (`design` capability) | `role_runner.py design` with `claude-opus-5-5`, `xhigh`; fallback `designer` with `gpt-6.2-sol`, `xhigh` | `designer` agent with `claude-opus-5-5`, `xhigh`; fallback `role_runner.py design --fallback` with `gpt-6.2-sol`, `xhigh` |
| Skill Builder trial execution and other non-review participants | `gpt-6.1-sol`, `xhigh` | `claude-opus-5-5`, `high` |
| Skill review role (review persona, grader, comparator, analyzer) | `role_runner.py review` with `gpt-6.2-sol`, `high` (up to `xhigh`); fallback `role_runner.py review --fallback` with `claude-opus-5-5`, `high` (up to `xhigh`) | `role_runner.py review` with the `review_model` setting (default `gpt-6.2-sol`), `high` (up to `xhigh`); see the capability table for fallback |

For a simple design-related edit, the main session may skip design or run `design --model` with `claude-sonnet-5-5` (`high`) or `gpt-6.1-terra` (`xhigh`).

Verify the role's effective model and effort from host records and relevant non-secret settings before relying
on its result, or rely on the enforcement the host's agent rules name, such as the mod's role pinning or the role
runner's verification. A requested value, role name, or agent guard acceptance is not evidence of the effective
model. If settings are missing, conflicting, or lower than the role requires, use the authorized main-session
fallback. Never silently substitute a model or effort, or change user settings to enable delegation.

For public research, check that the host exposes the required public search and fetch tools and that the
researcher role resolves to its pinned model and effort. If either condition fails, the main session continues
under the existing service-access rules.

## Astra use

- The pinned Astra runs in independent validation and the Astra steps in the advisor fallback lists need no
  model approval. Get the user's approval for every other Astra or Fable run through Claude Code
  `AskUserQuestion` or Codex `request_user_input` with free-text input. Name the Fable pin when offering the
  advisor. Follow [asking the user](asking-the-user.md), then pass `--user-requested` to the runner.
  The approval rule also covers direct `claude` and `codex` CLI runs.

## Advisor

- Follow [the advisor offer rules](asking-the-user.md#advisor). Give the advisor the open problem, known
  requirements, evidence it may read, and plugin source directory. The [role definition](../agents/advisor.md)
  specifies its output and read-only scope.
  Reserve the advisor for open problems and use the researcher or scout to gather evidence or classify records
  under a settled rule.
- Both hosts start on `claude-fable-5-2` at `high`. In Claude Code, spawn `hei5enbug-agent-setup:advisor`.
  If Fable is unavailable, run `role_runner.py advisor --host claude --fallback --assignment <file> --result <file>`.
  The runner tries `gpt-6.2-astra`, then `claude-opus-5-5`, both at `xhigh`. If the main session already runs
  Opus, pass `--main-is-opus` and handle the Opus step in the main session if Astra is unavailable.
- In Codex, run `role_runner.py advisor --host codex --model claude-fable-5-2 --user-requested --assignment <file> --result <file>`.
  It starts Fable through `claude -p`. If Fable is unavailable, the runner tries `claude-opus-5-5`,
  `gpt-6.2-astra`, and `gpt-6.2-sol`, in that order, all at `xhigh`. If Fable is already known to be
  unavailable, use `--fallback` without a model override. The status line reports the model that ran.
- For an assigned hard plan or design draft, use the advisor for candidates under the same approval rule.
  The main session or `designer` writes the file. The main session verifies critical claims and keeps decisions
  about problem definition, plans, trade-offs, and acceptance. The user resolves questions only they can answer.

## Worker model by difficulty

After applying the main-session rule for at most two tightly dependent files and offering the advisor for unclear
requirements, classify each assignment in order.

1. Closed spec means the assignment states the exact edit, runnable checks cover it fully, and the worker chooses
   no structure. A first implementation, a refactoring whose structure the worker chooses, or behavior stated only
   in existing tests or another module is open. If unsure, use open.
2. Hard work spans several modules or touches a public contract, security, concurrency, parsing, a migration,
   or a hook or guard. If unsure, use hard.

The worker cells and pins come from `runner.worker_routes` in the model registry.

| Spec | Difficulty | Cell | Primary | Fallback |
|---|---|---|---|---|
| Closed | Not hard | `closed` | `gpt-6-luna` / `high` | `claude-sonnet-5-5` / `high` |
| Closed | Hard | `closed-hard` | `gpt-6.2-sol` / `high` (up to `xhigh`) | `claude-sonnet-5-5` / `high` |
| Open | Not hard | `open` | `claude-sonnet-5-5` / `high` | `gpt-6.2-sol` / `high` |
| Open | Hard | `open-hard` | `claude-opus-5-5` / `high` | `gpt-6.2-sol` / `xhigh` |

For automatic routing, use the current host's worker when it runs the selected family.
In Claude Code, pass the choice as the `model` of the `hei5enbug-agent-setup:worker` agent call.
Otherwise use
`role_runner.py implementation --host <host> --worker-cell <cell> --instructions <worker definition>`
with the assignment and result files. For a Claude runner, pass each permitted edit directory with `--add-dir`.
Pass the heavy check commands with `--remote-plan <file>` as [Child runs](remote-compute.md#child-runs) says.
Pass `--fallback` after stopping the failed primary and inspecting its partial work. Pass `--effort xhigh` for
the closed hard primary only when the shared effort rule calls for it.

The `claude` route uses the cell's Claude model. If it fails, is unavailable, or stops on a usage limit, stop
delegation and report the cause. The `codex` route starts with the cell's GPT model or the configured GPT model.
Haiku and Terra remain fixed choices. Fixed model and effort settings take precedence over automatic selection.

The fixed GPT fallback applies to the `codex` route in Claude Code and to fixed GPT models in Codex. If the GPT
worker fails, is unavailable, or stops on a usage limit, stop it and inspect its partial diff under
[Failure and recovery](implementation-delegation.md#failure-and-recovery). Give the remaining work to the
implementation runner with the same `--worker-cell` and `--fallback` to select that cell's Claude model and effort.
If this fallback also fails, is unavailable, or stops on a usage limit, stop delegation and report the cause.

## Browser fact lookups

When the Aside Browser Tasks skill directs delegation, give `browser-reader` one read-only factual question, the
selected recipe, the exact output fields, and the plugin source directory. In Claude Code, spawn
`hei5enbug-agent-setup:browser-reader` at its definition's pin. In Codex, spawn `browser-reader` with `gpt-6-luna`
and `high` and without the main conversation history. Verify the pin using the host's agent rules.

- If the role is unavailable, run the selected skill recipe in the main session.
- Keep screenshots, visual or layout judgments, writes, and questions to the user in the main session.
- Relay only the requested facts and source URLs. If the reader reports a failed lookup, relay the failure and
  its diagnostic lines instead of giving an answer.

## Skill review and execution

A skill review role is read-only judgment work, including a review persona, grader, comparator, or analyzer. Use the
reviewer route from the table first, following the host's skill-worker instructions. If it is missing,
unauthenticated, limited, fails to start the pinned model, times out, or lacks model evidence, use the applicable
fallback in the capability table once. If neither route succeeds, continue in the main session.
The reviewer returns findings only. The main session reviews the same material once and makes the final decision.
Do not run another review round.

Skill Builder's trial execution and other non-review participants use the host's upper model from the table. A review
role follows the reviewer route even when Skill Builder requests grading, comparison, or analysis. Target-skill
metadata and frontmatter do not override these settings. Do not use `scout` as a review role or `reviewer` to write
trial output.

Ordinary method comparisons keep model and effort fixed on both sides. A specifically approved model or effort
comparison may vary only its one frozen candidate setting, in a disposable evaluation workspace. It cannot change
production role settings or promote its trial output into the repository. Keep an unqualified candidate inactive;
adopt a production change only with matched output-quality and recurring-token evidence that supports it for the
tested workload.

## Keep host and model identity separate

The execution host remains the same when the main model changes.

Before dispatching after a main-model or profile switch, and after session resume, revalidate the effective
role settings and relevant tool availability. Preserve each role's pinned model and effort. Never rewrite a
worker's model to match the main model.

For independent validation, follow [the validation reference](independent-model-validation.md).

## Capability pins

The source of these pins is `config/model-registry.json`, and this table must match its `capabilities` entries.

The five capabilities are `investigation` (local and public research), `implementation` (repository edits and
external tool work), `design` (UI code, visual design, diagrams or images, and technical design drafting), `language`
(drafting and rewriting text), and `review`. Every fallback is the other model family; a fallback that needs the other host's model runs through the role runner, and one the current host can run in-host uses the named agent.
The runner's mechanics are in [Claude Code agents](claude-agents.md#role-runner).

| Capability | Claude Code primary | Claude Code fallback | Codex primary | Codex fallback |
|---|---|---|---|---|
| investigation | `gpt-6-luna` / `high` (up to `xhigh`) (runner) | `claude-sonnet-5-5` / `medium` (`scout`) | `gpt-6-luna` / `high` (up to `xhigh`) (`scout`) | `claude-sonnet-5-5` / `medium` (runner) |
| implementation | `claude-sonnet-5-5` / `high` (`worker`, per-call `model`) | `gpt-6.2-sol` / `high` (up to `xhigh`) (runner) | Codex worker model setting, registry pair `gpt-6-luna` / `high` (up to `xhigh`) (`worker`) | `claude-sonnet-5-5` / `high` (up to `xhigh`) (runner) |
| design | `claude-opus-5-5` / `xhigh` (`designer`) | `gpt-6.2-sol` / `xhigh` (runner) | `claude-opus-5-5` / `xhigh` (runner) | `gpt-6.2-sol` / `xhigh` (`designer`) |
| language | `gpt-6.1-terra` / `high` (up to `xhigh`) (runner) | `claude-opus-5-5` / `high` (up to `xhigh`) (runner) | `gpt-6.1-terra` / `high` (up to `xhigh`) (runner) | `claude-opus-5-5` / `high` (up to `xhigh`) (runner) |
| review | `gpt-6.2-sol` / `high` (up to `xhigh`) (runner) | `claude-opus-5-5` / `high` (`reviewer`) | `gpt-6.2-sol` / `high` (up to `xhigh`) (runner) | `claude-opus-5-5` / `high` (up to `xhigh`) (runner) |

The Claude Code `review` primary uses the `review_model` setting in place of its default model. When that primary
resolves to a Claude model, the Claude Code `review` fallback is `gpt-6.2-sol` / `high` (up to `xhigh`) through the
role runner instead of the `reviewer` entry. An entry marked `(runner)` runs through the role runner, and an entry
marked with an agent name runs that plugin agent on its pinned model and effort.
