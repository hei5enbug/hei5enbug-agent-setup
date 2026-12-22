# Model pins

These repository development rules extend `AGENTS.md`. Apply them before changing this repository when
`PINS_VERIFIED_ON` in `tests/test_model_pins.py` is more than 14 days old.

1. Resolve the newest generally available model of every family in `pins` in `config/model-registry.json`, except GPT
   Luna, then set `PINS_VERIFIED_ON` to that date. Use the official
   [Claude models overview](https://platform.claude.com/docs/en/about-claude/models/overview), the
   [OpenAI model catalog](https://developers.openai.com/api/docs/models), and each host's model catalog, and exclude
   previews.
2. When a family has a newer release, update `pins` in `config/model-registry.json` and every reference in the same
   change until `tests/test_model_pins.py` passes.

GPT Luna stays at `gpt-6-luna`, `high` by default and `xhigh` under the effort rule (owner decision 2026-11-20, which
replaced the user selection of `gpt-5.6-luna` of 2026-10-20), until the owner explicitly changes it. `gpt-sol` and
`gpt-terra` change only by a recorded role comparison under the owner's 2026-11-20 replacement rules, so a newer Sol
release is not adopted by step 2 alone. The closed-hard worker uses `gpt-6.1-terra` at `xhigh`. The last fallback
for open work and the QA hard pin use `gpt-astra` (`gpt-6.3-astra`, `high`), the first fallback for open work uses
`claude-opus-5-6` at `high`, the QA default uses `gpt-sol` (`gpt-6.1-sol`, `high`), the design fallback uses
`gpt-6.1-terra` at `xhigh`, and `text_review` keeps `gpt-sol` (`gpt-6.1-sol`). Both open worker cells and the
Claude scout use `claude-haiku-5-5` at `medium` as their primary. The records of
[issue 214](https://github.com/hei5enbug/hei5enbug-agent-setup/issues/214), `evals/e2e/records/w3/214-*.json`, hold
the measurements behind these choices; `214-claude-5-6.json` holds the 2026-12-22 comparison of Haiku 5.5, Sonnet
5.5 and 5.6, and Opus 5.5 and 5.6 across the Claude roles.

Runtime files name models only by these full IDs; never add an alias or a runtime lookup of the newest release.

A skill sets no `model` or `effort` in its frontmatter. In Claude Code that key changes the model only for a turn the
user starts with `/name` and keeps the session model when Claude runs the skill, `context: fork` runs the skill in a
subagent that does not see the conversation history, and a Codex skill has no model key. A skill phase that needs a
pinned model sends that phase to a capability or an agent of `config/model-registry.json`, which both hosts run on the
same pins.
