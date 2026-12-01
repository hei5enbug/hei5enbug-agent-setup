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
| Implementation worker | `worker` uses the [GPT worker settings](model-routing.md#worker-model-by-difficulty). For the Sonnet runner and fallback, see [Codex implementation](codex-agents.md#implementation). | `implementation_worker` selects the [Claude Code implementation route](claude-agents.md#implementation). The `auto` and `claude` routes choose the Claude model by difficulty. The `claude` route stops on failure. The `codex` route uses the GPT worker settings. |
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

- For an assigned hard plan or design draft, use `claude-fable-5-2` at `high`. If unavailable, use
  `gpt-6.2-astra` at `xhigh` automatically and report the fallback in the result. Use the registry’s `runner.hard_draft` pins with
  `claude -p` for Fable and `codex exec` for Astra in the current worktree.
- Whenever the main session proposes `gpt-6.2-astra` for difficult work, get the user's approval for that run
  through Claude Code `AskUserQuestion` or Codex `request_user_input` with free-text input before dispatch.
  Follow [asking the user](asking-the-user.md). Pass `--user-requested` when invoking the role runner after approval.

## Worker model by difficulty

The main session chooses a worker's model per assignment on both hosts, within the `implementation_worker` and
`codex_worker_model` settings. Easy work is one cohesive change with a stated edit and checks that cover it fully: use
`haiku` in Claude Code and `gpt-6-luna` in Codex or from a GPT worker. Hard work is a behavioral change, several
modules or files, a public contract to keep, requirements stated only in existing tests, docstrings, or another module,
parsing, security, or concurrency: use `sonnet` in Claude Code and `gpt-6.2-sol` elsewhere. When unsure, use the
hard-work model.

- Claude Code: pass the choice as the `model` of the `hei5enbug-agent-setup:worker` agent call. With
  `implementation_worker` `auto` or `claude`, the mod allows only `haiku` or `sonnet`; a fixed `haiku`, `sonnet`, or `opus` allows
  only that model, which the call may omit; the mod denies every other model.
- GPT worker: `codex_worker_model` and `codex_worker_effort` default to `auto` and `high`. The fixed GPT choices
  on both hosts are `gpt-6-luna`, `gpt-6.2-sol`, and `gpt-6.1-terra` at `high` or `xhigh`. With `auto`, pass the
  difficulty choice as `--model` to the runner or as the model of a Codex `worker` spawn. The Codex agent guard
  enforces the selected model and the configured effort through `xhigh`. The Claude Code `sol` route uses
  `gpt-6.2-sol` at `high`.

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

Choose the independent reviewer from the actual model family that authored the deliverable, not from
the execution host. It uses the reviewer range, timing, and approval rules in
[independent model validation](independent-model-validation.md), never the `review_model` setting, which serves only
skill review roles. When both families materially contributed, record that contribution; the final authoring family
still selects the single reviewer. Do not claim independence from every contributor or add another review call.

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

The Claude Code `review` primary uses the `review_model` setting in place of its default model; independent
validation does not use it. When that primary
resolves to a Claude model, the Claude Code `review` fallback is `gpt-6.2-sol` / `high` (up to `xhigh`) through the
role runner instead of the `reviewer` entry. An entry marked `(runner)` runs through the role runner, and an entry
marked with an agent name runs that plugin agent on its pinned model and effort.
