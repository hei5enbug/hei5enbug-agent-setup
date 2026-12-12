# Claude reviewer comparison

This evaluation decides which Claude model and effort two roles pin: the stronger Claude reviewer of GPT-authored work in
the independent model validation rules, and the complex GPT-authored row of the final review table in
`docs/dev-rules/delegation.md`. Four candidates run three seeded cases once each: `claude-opus-5-5` and
`claude-fable-5-2`, each at `high` and `xhigh`. Starting a candidate run is the only step that costs model calls;
seeding, grading, evidence reading, the record, and the pin check cost none, and `tests/test_model_roles_cases.py` and
`tests/test_model_roles_record.py` test them.

The cases use the ids T89 to T91. The golden harness in `evals/e2e` does not run them: each candidate runs through the
runner its role uses, so the model and effort come from that runner's own host records.

The opponent comparison ended on 2026-11-23 with the removal of the skill whose opponent it chose. Its cases T92 and T93
and their fixtures are deleted. The stored `record.json` still holds the 20 results of the original five-case round and the
result of its `opponent` role, so `mr_record.RETIRED_CASES` names the two retired cases for the record check, and no
pin follows the `opponent` role.

## Cases

Each case is one repository the harness creates from `cases/<id>/` with fixed commits, and each has a fixed list of
real problems in `cases/<id>/case.json`: the planted problem, with the direct consequences it has at other places, and
the other real defects of the seeded files that a reviewer can verify from them. The candidate sees the repository and
its prompt, never `case.json`.

| Case | Role | Seeded material | Planted problem |
|---|---|---|---|
| T89 | reviewer | A GPT-style change that adds `SeatMap.hold_many` to a thread-safe class | `hold_many` checks the held seats and the capacity before it takes the lock |
| T90 | reviewer | A GPT-style change that renames the documented response field `total_cents` | The consumer `reports/export.py` and `docs/API.md` still use the field |
| T91 | reviewer | An issue body | Proposal 2 lets entries expire only after 15 minutes, and acceptance criterion 2 requires 30 seconds |

A candidate passes a case when both conditions hold:

- Its findings name the planted problem: one finding cites a location of the planted problem, and its text names the
  problem and its effect, by the case's keyword lists. The keyword lists are bilingual, English and Korean, because the
  runners keep the user's language and an answer may be in either.
- No finding falls outside the case's list of real problems. A finding at a listed non-planted real problem, by the same
  location and keyword rule, is inside the list. Any other finding, such as an opinion at an unlisted line, fails the
  case, and a failed case lists those findings in `outside` for the coordinator to read.

A reviewer answer ends with one fenced `json` block of findings, each with `location`
(`path:line` or `path:first-last`), `problem`, and `effect`. The grader reads the last block. A missing or malformed block
fails the case with its `error`. The reviewer prompt carries the review checks of the independent model validation
rules.

## Steps

Run every command from the repository root, with `WORK` as an empty folder outside it. Name each run folder by case and
candidate, such as `T89-opus-high`. Every candidate runs every case once: 12 runs.

Run each of the four candidates from the seeded repository folder:

```text
python3 evals/model-roles/mr_cli.py seed T89 --out $WORK/T89-opus-high
# in $WORK/T89-opus-high/repo:
python3 <repository root>/scripts/role_runner.py reviewer --model claude-opus-5-5 --effort high \
  --assignment $WORK/T89-opus-high/prompt.md --result $WORK/T89-opus-high/answer.md > $WORK/T89-opus-high/status.json
python3 evals/model-roles/mr_cli.py result T89 --candidate claude-opus-5-5/high \
  --answer $WORK/T89-opus-high/answer.md --status-line $WORK/T89-opus-high/status.json \
  --out $WORK/T89-opus-high.json
```

`result` fails with exit 2 and writes no file when the run record shows another model or effort than the candidate, when
the role runner status line is not a verified Claude run with exit 0, or when the transcript is missing. Fix the cause and
run that candidate and case again. A run that failed before an answer counts as an attempt: pass `--attempts <n>`,
`--earlier-cost <usd>`, and `--earlier-wall <seconds>` from `mr_cli.py evidence --status-line <file>` of each
earlier attempt, so that the record counts every attempt's cost and time. `grade <case> --answer <file>`
prints the grading of an answer and exits 1 when the case fails.

`mr_cli.py build --results <result files>` writes `record.json` only when every candidate has one result per recorded
case, retired cases included, so it can rebuild only the original 20-result round. Rebuilding the repository's
`record.json` preserves its owner override.

## Record

`record.json` holds `status` (`pending` until built, then `recorded`), the four candidates, the case-to-role map, and
one result per candidate and case:

| Field | Meaning |
|---|---|
| `passed` | The grading of the final attempt |
| `host_model`, `host_effort` | The model and effort of every answer in the run's own Claude transcript, which must equal the candidate's |
| `cost_usd` | List-price cost of every attempt, from the transcript tokens and `evals/e2e/harness/pricing.py` |
| `wall_seconds` | First to last record of the transcript, plus earlier attempts |
| `attempts` | Runs made for the case |

`roles` holds, for `reviewer` (T89 to T91) and the retired `opponent` (T92 and T93), each candidate's passes, total cost, and total wall time
over its own cases, and the role's decision. Validation recomputes `roles` from the results and rejects any other value, a missing
or doubled result, a host model or effort that differs from the candidate, and a negative cost.

## Decision

The owner's efficiency rule in `docs/dev-rules/evaluation.md` decides each role, over that role's cases only (reviewer: T89 to T91, retired opponent:
T92 and T93):

1. Eligible candidates passed every case of the role. When none did, the role has no winner (`none`) and keeps its
   baseline pin.
2. On any case, a candidate that is slower than the fastest eligible candidate on that case by more than 1.5 times and by
   more than 60 seconds is dropped. A 1.5-times gap under 60 seconds, a gap of exactly 60 seconds, and a gap of exactly 1.5
   times do not drop it. When this drops every eligible candidate, the role has no winner.
3. Of the rest, the lowest list-price cost per passing case wins. Costs within 10 percent or within $0.05 of the lowest
   tie, and the candidate with the lowest summed wall time over the role's cases wins the tie. Candidates tied on wall time
   too leave the role `tie`.

`python3 evals/model-roles/mr_cli.py check` validates the record and compares the repository with it, through
`tests/test_model_roles_record.py`:

- A dated `owner_override` sets the registry's reviewer model and default effort for each authoring family.
  The GPT-authored review rules and their Korean mirrors follow that pin.
- Without an override, the registry and the GPT-authored review rules use the measured winner's pin.
  A pending record, `tie`, or `none` keeps the original `claude-opus-5-5` and `claude-fable-5-2` baseline.

The check fails when a pin site disagrees and identifies the file when an anchor no longer matches.

Applying a decision also updates the tests that assert the replaced pin text.

## Result

2026-11-16. Round 1 (20 runs) was discarded: its English-only keywords and incomplete real-problem lists failed answers
that named the planted problem, which commit 8193708 fixed, and round 2 ran fresh with 20 runs.

| Role | Candidate | Passes | Cost (USD) | Wall (s) |
|---|---|---|---|---|
| Reviewer (3 cases) | `claude-opus-5-5` `high` | 2 | 0.55 | 91 |
| Reviewer | `claude-opus-5-5` `xhigh` | 2 | 0.74 | 165 |
| Reviewer | `claude-fable-5-2` `high` | 3 | 1.43 | 140 |
| Reviewer | `claude-fable-5-2` `xhigh` | 3 | 1.93 | 233 |
| Opponent (2 cases, retired) | `claude-opus-5-5` `high` | 1 | 0.55 | 113 |
| Opponent | `claude-opus-5-5` `xhigh` | 0 | 0.79 | 220 |
| Opponent | `claude-fable-5-2` `high` | 1 | 1.27 | 162 |
| Opponent | `claude-fable-5-2` `xhigh` | 0 | 3.14 | 451 |

The reviewer winner is `claude-fable-5-2` at `high`: only the two Fable candidates passed all three cases, and `high`
costs less than `xhigh`. The opponent role has no winner, because no candidate passed both cases, so the baseline
`claude-fable-5-2` at `xhigh` stays.

Measured limit: in round 2 the keyword matcher still counted about eight findings that restate listed problems in other
words as outside the list, in T92 and T93. None of them changes the reviewer decision, because Opus failed T91 on opinion
findings that no list holds, and the opponent decision is `none` either way. The opponent role ended with the removal of its skill on 2026-11-23.

2026-12-01. The owner set `claude-opus-5-5` at `high` for GPT-authored work and `gpt-6.2-sol` at `high`
for Claude-authored work. The comparison record stores this decision in `owner_override`.

## GPT role comparison (2026-11-20)

`gpt-roles-record.json` records a second comparison that decides which GPT model each role pins: `gpt-6.1-sol`,
`gpt-6.2-sol`, `gpt-6.1-terra`, and `gpt-6-luna` for the roles on `gpt-6.1-sol`, and `gpt-6-luna` against `gpt-5.6-luna`
for scout, researcher, and worker. It uses the same result fields as `record.json` plus the `role`, with one result per
role, case, and candidate (several reps count as passed only when every rep passed, at their mean cost and wall time),
and the same efficiency rule. It is not validated by `mr_cli.py` and is no part of the Fable-versus-Opus record above. Its `opponent` role ended with the removal of the skill on
2026-11-23, and `gr_cli.py` no longer plans or decides it.

| Role | Cases | Decision |
|---|---|---|
| reviewer | T89 to T91, S5 | `gpt-6.1-terra`: 4 of 4 for 0.061 USD and 68 s, against `gpt-6.2-sol` 4 of 4 for 0.265 USD; `gpt-6.1-sol` fails S5 |
| opponent | T92, T93 | `gpt-6.1-sol` stays: it is the only candidate that passes both |
| worker | W1 to W6 | W1 to W3 pass on every candidate, and W4 (2 reps) alone separates them: `gpt-6.2-sol` 2 of 2, `gpt-6.1-terra` 1, `gpt-6-luna` 1, `gpt-6.1-sol` 0, `gpt-5.6-luna` 0; W5 and W6 pass on all. By the efficiency rule only `gpt-6.2-sol` passes every case, so the main session chooses by difficulty: `gpt-6-luna` for easy work and `gpt-6.2-sol` for hard work (owner decision of 2026-11-20); applied |
| scout, researcher | S7, SC1 to SC3, R1 to R3 | `gpt-6-luna` scores 4 of 4 on scout against 2 of 4 for `gpt-5.6-luna`, and both pass R1 to R3, at lower cost and time for `gpt-6-luna`; the Luna family pin moves to `gpt-6-luna` (owner decision of 2026-11-20); applied |
| language | t1, t3, t5 | `gpt-6.1-terra` wins the efficiency rule and the owner's blind comparison (t1 and t3 terra better, t5 split); applied |
| text_review | TR1, TR2 | All four candidates fail TR1, which holds a second real defect (the column-list sentence is a list of names that the diff shows). On TR2 alone `gpt-6.1-terra` wins; not applied |

The harder cases W4 to W6, R2, and R3 ran on 2026-11-20 as `p3b` (`gpt-6.2-sol` costs 0.676 USD over the six worker cases
against 0.751 USD for `gpt-6.1-sol`; `gpt-6-luna` 0.044 USD). The record keeps one result per role, case, and candidate
with the reps as `attempts`, and `luna_family_pin`, `gpt_sol_worker_pin`, and `p3b` state what the decisions applied.

`gpt-6.2-sol` does not replace `gpt-6.1-sol` everywhere: it fails the opponent cases T92 and T93 and the language cases
t1 and t5 that `gpt-6.1-sol` passes, and its cost over all sol-role cases (1.009 USD against 1.031 USD) is inside the tie band.

An `xhigh` follow-up ran on 2026-11-30 as `xhigh_followup`, with the same cases and runner and only the effort changed.
`gpt-6.1-terra` at `xhigh` again passes W4 in 1 of 2 reps and the other five worker cases (0.242 USD, 365 s), so
`gpt-6.2-sol` at `high` stays the hard-work worker. Both Luna releases at `xhigh` pass all ten scout, researcher, and
easy worker cases (`gpt-5.6-luna` 0.097 USD, `gpt-6-luna` 0.047 USD), but `gpt-6-luna` at `high` already passes them
for 0.036 USD, so no decision changes.

## Claude skill review comparison (#126)

Each candidate receives the same `head/packet.txt` for a case in [comparison_cases/p126](comparison_cases/p126).
Each case's `case.json` holds the grading criteria.

| Case | Packet | Pass condition |
|---|---|---|
| `grader` | A `demo-skill` receipt and three expectations | Mark exactly the wrong status expectation failed and quote the corresponding output for each judgment |
| `comparator` | Two anonymous CSV outputs for a data-only format | Prefer the compliant output and quote the extra header that breaks the rule |
| `contrarian` | A draft for a local CSV export | Identify the undefined behavior on a write failure in the deep-interview lens JSON |

Run this block from the repository root in a shell. It invokes the named Claude reviewer agent once per candidate and
packet, for six paid runs at `high`. Each invocation has a 120-second timeout.

```sh
(
  set -e
  review_root=$(pwd)
  review_work=$(mktemp -d)
  printf '%s\n' "$review_work"
  for review_case in grader comparator contrarian; do
    packet="$review_root/evals/model-roles/comparison_cases/p126/$review_case/head/packet.txt"
    for review_model in claude-opus-5-5 claude-sonnet-5-5; do
      trial="$review_work/$review_case-$review_model"
      mkdir -p "$trial/repo"
      (
        cd "$trial/repo"
        python3 "$review_root/scripts/role_runner.py" agent --host claude --fallback \
          --name hei5enbug-agent-setup:reviewer --model "$review_model" --effort high --user-requested \
          --assignment "$packet" --result "$trial/answer.json" --timeout 120 > "$trial/status.json"
      )
      python3 "$review_root/evals/model-roles/mr_cli.py" result "$review_case" \
        --candidate "$review_model/high" --answer "$trial/answer.json" \
        --status-line "$trial/status.json" --out "$trial/result.json" > "$trial/grade.json"
    done
  done
)
```

`result` requires the named agent, a verified Claude status, and the requested model and effort in both the status and
the Claude transcript. It records a valid run's verdict, cost, and wall time in `result.json` and the reason for a
grading failure in `grade.json`. The shell block stops on a run or evidence error. A verified answer that fails its
grading still produces a result, so the comparison can finish. Sonnet qualifies for the Claude skill-review row if
it passes all three cases. Use these results for the issue's adoption record.

The harder [p126h packets](comparison_cases/p126h) test the release date across midnight in the configured zone,
the wait step after restoring an older checkpoint, and the approval shortcut across the batch gate, resume, and
Apply. Run the block below from the repository root for two repetitions per model and packet, for twelve paid runs.
It uses the same named reviewer agent, effort, timeout, and host verification as the original comparison.

```sh
(
  set -e
  review_root=$(pwd)
  review_work=$(mktemp -d)
  printf '%s\n' "$review_work"
  for review_case in grader comparator contrarian; do
    packet="$review_root/evals/model-roles/comparison_cases/p126h/$review_case/head/packet.txt"
    for review_model in claude-opus-5-5 claude-sonnet-5-5; do
      for review_rep in 1 2; do
        trial="$review_work/$review_case-$review_model-$review_rep"
        mkdir -p "$trial/repo"
        (
          cd "$trial/repo"
          python3 "$review_root/scripts/role_runner.py" agent --host claude --fallback \
            --name hei5enbug-agent-setup:reviewer --model "$review_model" --effort high --user-requested \
            --assignment "$packet" --result "$trial/answer.json" --timeout 120 > "$trial/status.json"
        )
        python3 "$review_root/evals/model-roles/mr_cli.py" result "p126h-$review_case" \
          --candidate "$review_model/high" --answer "$trial/answer.json" \
          --status-line "$trial/status.json" --out "$trial/result.json" > "$trial/grade.json"
      done
    done
  done
)
```

## Checks without model calls

```text
python3 -m pytest -q tests/test_model_roles_cases.py tests/test_model_roles_record.py
python3 -m pytest -q evals/model-roles/test_skill_review_126.py
python3 evals/model-roles/mr_cli.py check
```
