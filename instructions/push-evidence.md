# Whole-suite evidence

This reference defines the evidence for a push. [Acceptance](implementation-execution.md#acceptance) covers other checks.

- Find every command that makes up the repository's whole test suite in its instructions, README, or CI. Ask the user
  once which commands to use if none are named. Save the suite with
  `python3 "<plugin-root>/scripts/required_checks.py" suite '<command>' ...`. Update the saved list when the suite changes.
- For each source ref selected for a push, run every required command through
  `python3 "<plugin-root>/scripts/required_checks.py" run -- <command> [args...]` with that ref's exact tip checked
  out in a clean working tree. Use one quoted argument per suite command. Use `sh -c '<command>'` inside that
  argument for a command that needs shell syntax, and use the same argument vector with `run`. Reuse passing records
  for the same repository, commit, and command. Deletions and dry runs need no evidence. Use the
  [push target rules](../docs/guards.md#whole-suite-evidence) for tags, submodules, and explicit refspecs.
- Fix each failure caused by the change before pushing. If a failure appears unrelated, show the user the command,
  the failing tests when the output identifies them, and the evidence for that conclusion. Ask once whether to fix
  it first or push anyway.
- If the user chooses to push anyway, run
  `python3 "<plugin-root>/scripts/required_checks.py" allow --commit <commit>` for the commit the user approved.
  Approval covers the failed runs already recorded for the saved suite at that commit.
