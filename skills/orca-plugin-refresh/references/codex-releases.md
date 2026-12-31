# Codex release updates

Before the Codex plugin install, the script resolves each selected Git marketplace's newest
`v<major>.<minor>.<patch>` tag from its remote and writes the commit that tag points to (the peeled commit of an
annotated tag) to its `config.toml` ref, not the tag name, because Codex reinstalls a marketplace pinned to an annotated
tag name at every start. Preview tags are excluded. The tag name stays in the pins and reports. A ref that is already
the commit of an advertised tag counts as pinned to that tag.
It snapshots the installed versions first because even `codex plugin list` can trigger an automatic update.
If the initial install gate defers Codex before ref selection, it leaves refs unchanged, a tag-name ref included, and runs
no Codex command for configured Git marketplaces; the install job pins the commit when it actually installs.

A marketplace with no release tag keeps its ref and gets `codex_marketplace_untagged`. The script runs no explicit
upgrade or install for it and continues with other marketplaces. Report that any Codex start can still install its
untagged commits until it has a tag or the user sets its ref. A configuration read or update failure stops Codex
commands for that run.

## Hook trust

`codex_hooks_need_trust` means hooks remain untrusted or could not be verified. This plugin retains its existing
check of a clean official checkout before trusting its own hooks: HEAD must be advertised by the official remote
for `main` or a `v*` tag, or contained in its current `main`. A Git-marketplace companion's hooks are trusted without
another question only when all of these checks pass:

- Each hook identifies that companion, its source file is inside the installed folder, and its command points into
  that folder without shell chaining or mutable Git/install metadata.
- The install marker's source equals the configured marketplace source, its ref equals the pinned commit, and
  its revision equals the commit that the remote currently advertises for the pinned tag.
- Every installed file matches that commit's plugin directory, with no extra files except Git metadata and the
  marketplace install marker. Symlinks and unsupported plugin sources are refused.

A companion whose Codex marketplace has `source_type = "local"` is checked the same way against its source folder,
whether or not it was installed in this run. Each hook must pass the first check above against the installed folder.
The source folder must be an absolute path with a clean `git status --porcelain`, and every installed file must match
the plugin directory at the source's HEAD commit. Only files that Python generates may stay as extras: `.pyc` files in
`__pycache__` and the text files of an `.egg-info` folder. Any other extra or missing file, also one that Git ignores,
or any difference is refused. A companion with no installed folder or no untrusted hook gets no warning and no write.
Hooks of plugins not named for the run are never written.

The script uses Codex's `config/value/write` to trust the current hashes and confirms them with `hooks/list`.
Report `codex_hooks_trusted: true` on success. Otherwise report `codex_hooks_need_trust` with its reason and ask the
user to review the remaining hooks in `/hooks`; Codex skips them until trusted.

## A command that gives no answer after the install

When `codex plugin add` or the `codex plugin list` after it times out, fails, or returns unreadable output, the script reads
the installed folder from disk. If this run replaced the folder and it passes the usual file checks, the update counts as installed
with the warning `codex_install_unlisted`, and hook trust and the session resumes go on. Report that warning. If the folder
did not change, fails a check, or Codex answers that the plugin is missing or disabled, the update ends with its error.

## CLI update

The Codex install gate also controls `codex update`. Run it once before the first plugin install, under the
install lock. Read the CLI release before the final gate check, then dispatch the update immediately after it passes.
For the CLI update, include rollout files held open by live Codex processes in every profile. The plugin install gate
checks the caller's `CODEX_HOME`. If a turn blocks the CLI update, defer the install job so the helper can retry.
An installed-only refresh reads the current Codex CLI release for comparison.

Report `hosts.codex.codex_cli` when present, including `status` (`updated`, `current`, `failed`, or `skipped`),
and the `before` and `after` releases from `codex --version`. A missing CLI reports `reason: codex_missing`.
A failure reports `exit_status`, `detail`, and a `codex_update_failed` warning. The plugin install can proceed.

## Sessions that need a resume

For a Codex session that has run a turn, `apply` compares its process start with the selected plugins' install-marker
times and compares its known CLI release with the installed release. A process on an older release or one that
predates an installed folder follows the resume checks in [Resume a session](resume.md). `apply` resumes it when it is idle with an empty
input line (`done` with `resumed`) and hands a busy one to the helper with the remaining action `resume`. When a resume
check fails it is `skipped` with `codex_plugin_folder_replaced` or `codex_cli_outdated`, `resume_check`, and
`resume_approval_needed`. Offer its resume in step 6. The folder check excludes processes started after installation
and sessions that have never run a turn.

## Busy sessions and the install gate

The install gate names every Codex rollout that is busy under the [turn boundary rule](safety-and-limits.md#safety-and-limits)
and was either modified in the last 30 minutes or held open by a live Codex process. When the process list is unreadable, no rollout can
be ruled out by age or by an ended process: every rollout that has not recorded the end of its turn is kept, and the
install is deferred with `update_deferred_unknown_session_state` (its `rollouts` and `process_list_failed` name them).
The script matches each rollout to an Orca terminal through the Codex session markers'
transcript path, finds the origin of each run and whether it is stale (more than 24 hours since its origin's last prompt),
and waits for non-interactive runs that are not stale without a question. `update` defers the Codex install and asks one
`codex_install` question per other busy session; `references/busy-sessions.md` holds the options, the `end` steps, and the
install job that `decide` starts. A rollout whose process the job ended no longer holds the install back while no live
process holds it open.
