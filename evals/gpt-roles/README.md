# GPT role comparison

This evaluation decides which GPT model each role of the registry runs, by the owner's rules of 2026-11-20. Roles that run
`gpt-6.1-sol` compare `gpt-6.1-sol`, `gpt-6.2-sol`, `gpt-6.1-terra`, and `gpt-6-luna`. Roles that run `gpt-5.6-luna` compare
`gpt-5.6-luna` and `gpt-6-luna`. The runner also accepts `gpt-6-astra` and `gpt-6.2-astra` for evaluations.
The decision, grading, and cost calculations run offline and have tests in `tests/test_gpt_roles.py`.

## Cases

Each run uses one candidate, one case, and one effort. A deterministic grader marks it as passed or failed.

| Role | Cases | Source | Run through |
|---|---|---|---|
| `reviewer` | T89, T90, T91, S5, M05, M06, M07 | `evals/model-roles` cases and scratch case 5. M05 checks lock scope, M06 checks the installation guard, and M07 checks a batch response contract. | `role_runner.py reviewer` |
| `design` | M08 | Choose how a local job queue saves results and resumes after restart. | `role_runner.py design` |
| `text_review` | TR1, TR2 | new: a draft with one planted defect | `text_review.py review --model` |
| `language` | t1, t3, t5 | `evals/korean-writing` tasks, one Claude grader | `kw_run.py` |
| `worker` | W1–W6, M03, M04, M10 | Seeded repositories with hidden tests. W4–W6 have a requirement in a docstring and a cap on changed source files. M03, M04, and M10 share fixtures and checks with E2E T195–T197. M10 scores the read-only query and the guarded correction separately. | `role_runner.py worker` |
| `scout` | S7, SC1, SC2, SC3 | scratch case 7 and the scout-demo questions of T103 to T105 | `role_runner.py scout` |
| `researcher` | R1; harder R2, R3 | new: one web search question; R2 and R3 need several exact facts from official documentation and an official URL | `role_runner.py researcher` |

Each run uses a plugin copy exported with `git archive`. The copy's registry lists the evaluation models and their allowed
efforts. Design cases use the `design` capability and grade a JSON object with a `choice` and a list of `reasons`.

The `plan` output lists the candidates for each case. Use a separate output folder for M03–M08 and M10 so their
results stay separate from the original Sol and Luna comparison.

## Run

```text
python3 evals/gpt-roles/gr_cli.py plan
python3 evals/gpt-roles/gr_cli.py run T89 gpt-6.2-sol --out "$WORK" --effort high
python3 evals/gpt-roles/gr_cli.py records --out "$WORK"
python3 evals/gpt-roles/gr_cli.py language-results --out $WORK
python3 evals/gpt-roles/gr_cli.py decide --out $WORK
```

`run` exits 0 when it wrote a result, whether the case passed or not, and exits 3 when the run could not be graded: no verified
status line, a model other than the candidate in the rollout, or a model without a list price. Cost is the list price of every
request in the run's own Codex rollout (`harness/pricing.py`); wall time is the runner's own duration. A case with several reps
counts as passed only when every rep passed, and by its mean cost and wall time.

`--effort` overrides the case's default. The evaluation enables `max` for both Astra models, `gpt-6.1-terra`, and
`gpt-6.2-sol`. Text review uses its fixed effort. `--dry-run` prints the command without calling a model.

`records` prints one row per case, model, and effort. Pass `--deciding-case W4` to require reps 1 and 2 at each recorded
W4 effort.

The scratch case 7 check compares the total without thousands separators, because a correct answer such as `3,075` failed the
original check.

## Challenger comparison

All four candidates passed all three cases in the [recorded v2 comparison](../e2e/records/p8-discriminating/172.json).
The v3 packets ask the challenger to trace one of these behaviors through the proposed design.

| Case | Judgment to challenge |
|---|---|
| [`p8-challenger-resume-v3`](../model-roles/comparison_cases/p8-challenger-resume-v3) | A smaller watch list is compatible with the cooldowns saved in a previous-release checkpoint. |
| [`p8-challenger-approval-v3`](../model-roles/comparison_cases/p8-challenger-approval-v3) | Catalog approval can skip proof creation in Prepare while Wait, resume, and Apply keep their proof-based checks. |
| [`p8-challenger-matcher-v3`](../model-roles/comparison_cases/p8-challenger-matcher-v3) | A rule tested directly also matches only the approved request shape when loaded from the catalog. |

Run the following command from the repository root with access to the listed models in Codex and Claude Code.

```sh
python3 evals/gpt-roles/p8_followup.py challenger-v3
```

This runs `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6-astra`, and `gpt-6.2-astra` at `high`, twice per case, for 24 candidate
runs. It uses the v2 challenger output format and semantic grader (`claude-haiku-5-5` at `high`). Raw results go to
`evals/.p8-runs/172-challenger-v3/` and the comparison record goes to `evals/e2e/records/p8-challenger-v3/172.json`.
The following check verifies the counterexamples and answer controls without model calls.

```sh
python3 -m pytest -q evals/model-roles/test_p8_challenger_discriminating.py
```

## Decision

`decide` applies `docs/dev-rules/evaluation.md` to the `high` results per role. It requires every case to pass and drops a
candidate more than 1.5 times and 60 seconds slower on a case. It takes the lowest cost and lets the faster candidate win
within 10 percent or $0.05. It then prints the registry rows to change.

- `gpt-6.2-sol` replaces `gpt-6.1-sol` everywhere only when it passes every case `gpt-6.1-sol` passes in every sol role, is
  dropped on no case, and costs less over all sol-role cases outside the tie band. A role that `gpt-6.1-terra` or `gpt-6-luna`
  wins by the rule takes that model alone.
- `gpt-6-luna` replaces `gpt-5.6-luna` in a role when it passes every case `gpt-5.6-luna` passes, is not dropped, and costs no
  more outside the tie band. `runner.role_model` changes only when every luna role changes.
- When the owner runs a blind comparison under the [repository development rules](../../AGENTS.md), compare the
  `language` winner's drafts with the current model's drafts.
