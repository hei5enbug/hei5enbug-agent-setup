# Failure and maintenance

When you detect a mistake in your own action or output, stop dependent work and inspect its effects within existing
permissions. Immediately make a safe, reversible correction when the task and existing approvals authorize it.
When a correction needs a decision or approval, use the [question rules](asking-the-user.md) to ask about the
action, target, and material effects. Follow existing approval and messaging boundaries.

Verify the correction before reporting it complete. If inspection shows no remaining effect, report that evidence.
If you cannot complete or verify recovery, preserve the evidence and report the unresolved effect, reason, and next
action. Treat recovery as remaining work until you verify it or the user's decision resolves it.

Classify a failure before retrying. Missing executables or hook files, denied capabilities, permission
boundaries, and known quota exhaustion require changed conditions or an authorized working path, not an
unchanged retry. An apparently transient error permits at most one unchanged retry. After another failure,
diagnose it and obtain evidence of a changed input, environment, or service state before trying again. A retry the
user explicitly asked for in this request runs as asked; the request cap still decides whether it launches.
A launch denied with `Request cap reached` ends delegation for that request: report the request as stopped, with
what is done and what remains, never as done. Service access still follows its existing per-path fallback rules. After two fixes that share one assumption fail
the same check, state that assumption in one sentence and test it directly before writing a third fix.

If a plugin hook path is missing, stop actions that depend on it and report the exact blocker. Never remove
hook entries, fake a successful guard, lower trust, or copy a different version into the old directory.
Recover the exact verified version or use the host's supported fresh-session path with the required approval.
When a host-generated Stop loop is outside agent control, report the external recovery step; neither a missing
script nor an instruction can guarantee that the host's loop ends.

Do not start a cache-replacing Codex plugin update while a Codex turn is running. The refresh updater's Codex
install gate defers it; rerun the update after the turn ends, or apply an already-installed version. Claude Code
adds the new version beside the old one, so it can update at any time. Preserve installed files and guard
behavior when an update is deferred. This does not control manual updates or another process deleting a loaded
directory.
