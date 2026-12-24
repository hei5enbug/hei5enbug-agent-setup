# Repository development

> These instructions apply only when developing this repository. Plugin hooks load only `instructions/session/`, not
> this file. Everything under `instructions/` is plugin runtime behavior shipped to users, not a repository development
> rule, and it also governs work on this repository. When the host did not load those rules, first read
> `instructions/session/core.md`, `instructions/session/common.md`, and the file for the current host.

- Goal (owner, 2026-11-20): every skill, agent, and instruction produces the output its requirements define, at no
  lower quality, for the least cost and wall time.
- Review requirements before implementation. When an incorrect or undefined term, several plausible interpretations,
  a contradiction, or a missing decision could materially change the result, scope, contract, or acceptance criteria,
  explain the interpretations and their impact, then ask the user. When code, schemas, a glossary, or an existing
  agreement leaves only one interpretation, apply it and state the basis. Until a decision only the user can make is
  resolved, edit no file and change no external state; continue only read-only investigation that does not
  presuppose the answer.
- Before changing hooks, agents, skills, settings, or plugin structure, or before stating or relying on what Claude
  Code or Codex can or cannot do or how a host feature behaves, check the current official Claude Code and Codex
  documentation and the installed version for that area, including features such as mods, hook events, settings, and
  agent options. Prefer a supported feature that covers the need over custom code, and state which features you
  checked and why you chose the approach. Register each host-capability statement with its page, quote, and
  verification date in `config/host-facts.json`; `tests/test_host_facts.py` rejects an unregistered limitation phrase
  and an entry older than 30 days.
- Every change must improve, or at least preserve, both the recurring token and context cost of normal use and the
  quality of its output. When they conflict, quality wins (owner, 2026-10-27): choose the option with the higher
  measured quality, never adopt one that lowers quality to save tokens, and record any added cost with its
  measurement in the change report. Preserve correctness and required validation while reducing unnecessary
  instruction loading, repeated reads, tool calls, and duplicated content. Reuse loaded instructions and validation
  results only while their relevant inputs remain unchanged. During local work, run the checks the change affects;
  broaden them for unresolved risks.
- Place each piece of work in the first option that passes its cases and meets the quality and efficiency rules.
  First check whether a deterministic script, check, test, or hook can do or enforce the work, and test it against
  the cases when it can. Then consider a skill or agent pinned to a model chosen under `docs/dev-rules/evaluation.md`,
  followed by the main session. A skill whose process and output barely vary always runs on the cost-effective model
  its measurement chose.
- A change to a rule, skill, agent, hook, or route of this plugin is adopted when the same check reproduces the
  problem before the fix and passes after it (owner decision, 2026-12-04). Show the problem with a failing
  deterministic test or, for text a model reads, one real run in which it appears. Check behavior that only Codex
  has once on Codex as well. A change whose problem no check reproduces stays open as undecided. Never close or
  drop it, and never call an existing rule sufficient, on a judgment alone. Only a decision that compares models
  with each other to choose a model or effort level follows the measurement rules in `docs/dev-rules/evaluation.md`
  and requires a record under `evals/e2e/records/` written by `evals/e2e/harness/cli.py record`.
  - For a change to how text people read is written, scripts check the form requirements. The owner compares the
    before and after texts blind only when the owner says they will or answers yes when asked at the start of the
    work to run the comparison. When the owner compares the texts, the change passes only if the owner judges the
    after text the same or better.
- When the work on an issue ends, whether the issue closes or stays open, write the result of each acceptance criterion
  in a comment: passed, failed, or not checked. A criterion has passed only when every run of its check on the final
  version passed; a later pass on the same version does not replace a failure. When a criterion failed or was not
  checked, keep the issue open, unless the owner accepts closing it and an open follow-up issue carries that criterion;
  the comment then names the owner's decision and links the follow-up issue. That exception never closes a change whose
  problem no check reproduced. The same holds for an issue that a commit or a pull request closes through a keyword.
- Before designing or running an evaluation that costs model calls, writing issue acceptance criteria, choosing among
  measured candidates, changing how a rules file, skill, or instruction listed in `config/writing-surfaces.json` writes
  text people read or changing `scripts/text_review.py`, or changing the model of the `language` capability or of `scripts/text_review.py`, read
  `docs/dev-rules/evaluation.md`.
- Before planning improvement work that spans several issues, read `docs/dev-rules/improvement-goals.md`.
- Keep on an always-loaded surface, meaning a skill description, a `SKILL.md` body, or a session instruction file,
  only the rules that every run of that surface needs. Move a rule needed only under a condition to a reference file,
  and leave one entry line on the surface in the form "Before <action>, read <reference>." Reading that reference and
  stopping when it is missing follow the session core's conditional-instruction rule. A change that implements an
  issue reports its quality evaluation result and the before-and-after size, in lines or tokens, of the
  always-loaded text it changes. Put a development rule that only one action needs in `docs/dev-rules/` behind a root
  trigger line, never in a nested `AGENTS.md`, which Codex does not load below its working directory.
- Maintain a complete, meaning-equivalent Korean mirror of every human-readable English Markdown file at
  `docs/ko/<repository-relative source path with the final .md replaced by .ko.md>`, and update, move, or delete each
  source and its mirror together. Start each mirror with its title, then a quoted block that links the English source
  by relative path and states that the mirror is non-authoritative and never read during execution. Keep every
  `.ko.md` file out of `skills/`, `agents/`, and `instructions/`, and never link to one from a file under those
  folders; only a root reader document such as `README.md` may link Korean mirrors.
  Do not duplicate code, schemas, test fixtures, generated artifacts, or non-English documents.
- Before changing a skill, read `skills/skill-builder/SKILL.md` unless its current contents are already loaded: for a
  direct edit only its "Portability contract", "Core loop", and "Translated mirrors" sections, and the whole file to
  create a skill or to take its evaluation path. Follow its direct-edit or evaluation path as the change requires. For
  plugin structure, manifests, or hooks, use `plugin-creator` when the host provides it and preserve the existing
  plugin contracts.
- Keep shared behavior in one canonical source and isolate only actual host differences. A rule the session
  instructions already state belongs there alone; reference it instead of restating it.
- [Rule enforcement](docs/rule-enforcement.md) pairs each written rule with the check that enforces it. When a user
  correction repeats a written rule that no check enforces, raise it a level in the same change as that file
  describes and update its row. Remove a written rule once its check makes the mistake impossible.
- Before creating an issue, search the existing ones. Write issues, pull requests, comments, and commit messages in
  English and follow the existing issue conventions. "Public boundary" at the end of this file governs what any file,
  commit, or message may contain.
- Choose the owner and the worker of repository implementation under the session delegation rules. Bounded read-only
  evidence goes to `scout`, the first draft of a text people read to the main session, and its Korean wording and
  whole-document review to `writer`. A change that is not trivial gets one final review after all its work. Before
  delegating repository work to a subagent, a CLI process, or a Codex role, before changing a role in
  `.codex/agents/` or a plugin agent definition, or before choosing or running that final review, read
  `docs/dev-rules/delegation.md`.
- An assignment to a subagent states completely the target, constraints, checks, return format, and every field the
  delegation rules require, and nothing unrelated.
- Before committing, changing any version, tagging, publishing a release, or installing the plugin, read
  `docs/dev-rules/release.md`.
- Before changing this repository, when `PINS_VERIFIED_ON` in `tests/test_model_pins.py` is more than 14 days old,
  read `docs/dev-rules/model-pins.md`.
- When tests skip because the Orca CLI is not installed, ask the user whether to install Orca and rerun them before
  you report the checks as passing.

## Public boundary (protected)

This repository, every commit in its history, and every tag, branch, issue, pull request, review, and comment on it
are public. None of them may contain:

- a local absolute path from a real machine, or a real user name, host name, or home folder;
- a secret, credential, token, private key, account identifier, internal URL, or other security-sensitive detail;
- content specific to a private organization or to a plugin that is not public: its names, products, services,
  repositories, infrastructure, schemas, ticket keys, people, or channels.

Write examples, fixtures, and evaluation data with clearly fictional values only, such as `example.com`,
`/home/test`, `/tmp/work`, `<plugin-root>`, `ABC-123`, and `demo` schemas. Keep this repository generic: it never
names or describes a plugin that depends on it.

Before every commit, run `python3 -m pytest tests/test_public_boundary.py` and inspect the staged diff and the
message for these values; fix every finding before committing. When such a value is found in published history,
stop and report it to the owner, and rewrite history only with the owner's explicit approval.

Change, weaken, move, or remove this section only when the owner explicitly asks for that change in the current
conversation and names this section. Make that change alone in its own commit, with no other change, and update the
section hash in `tests/test_public_boundary.py` in the same commit. A request for any other work never authorizes it.
Keep this section last in this file.
