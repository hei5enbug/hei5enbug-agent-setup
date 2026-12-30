"""Run-time limits and failure messages shared by every hook script.

Each hook gets half of the timeout its registration declares, counted from when its launcher started. A hook that
runs out of time stops and answers on its own: a hook whose output can deny a call denies it with a message that
says the machine is busy, or that a push is too large to scan in time when the deadline passed while it scanned a
push's commits; every other hook ends with status 0 and no output so the agent's work continues. The declared
timeouts live here once, and a test compares them with every hooks file.
"""

from __future__ import annotations

import io
import json
import math
import os
import signal
import struct
import sys
import time
from dataclasses import dataclass

PLUGIN = "hei5enbug-agent-setup"
STARTED_AT = "HEI5ENBUG_HOOK_STARTED_AT"
MAX_AGE_SECONDS = 120
SLACK_SECONDS = 0.5
PROJECT_HOOK = "project_public_boundary_hook"

# The declared host timeout in seconds of each hook script on each event it is registered for.
DECLARED_TIMEOUTS = {
    ("session_context.py", "SessionStart"): 10,
    ("session_context.py", "SubagentStart"): 10,
    ("session_context.py", "UserPromptSubmit"): 5,
    ("approval_guard.py", "PreToolUse"): 10,
    ("approval_guard.py", "PermissionRequest"): 10,
    ("approval_guard.py", "PostToolUse"): 10,
    ("approval_guard.py", "PostToolUseFailure"): 10,
    ("approval_guard.py", "UserPromptSubmit"): 5,
    ("datagrip_guard.py", "PreToolUse"): 10,
    ("datagrip_guard.py", "PermissionRequest"): 10,
    ("public_boundary_hook.py", "PreToolUse"): 30,
    ("required_checks_hook.py", "PreToolUse"): 5,
    ("bash_pretool_checks.py", "PreToolUse"): 40,
    ("orca_placement_hook.py", "PreToolUse"): 5,
    ("orca_send_guard.py", "PreToolUse"): 5,
    ("question_guard.py", "PreToolUse"): 5,
    ("question_guard.py", "Stop"): 5,
    ("code_comment_hook.py", "UserPromptSubmit"): 5,
    ("code_comment_hook.py", "Stop"): 5,
    ("orca_status_hook.py", "PostToolUse"): 10,
    ("orca_status_hook.py", "UserPromptSubmit"): 10,
    ("orca_status_hook.py", "Stop"): 10,
    ("orca_mail_events.py", "SessionStart"): 5,
    ("orca_mail_events.py", "Stop"): 5,
    ("orca_mail_wake.py", "SessionStart"): 300,
    ("orca_mail_wake.py", "FileChanged"): 300,
    ("orca_mail_wake.py", "Stop"): 300,
    ("language_guard.py", "Stop"): 5,
    ("language_guard.py", "PostToolUse"): 5,
    ("final_report_hook.py", "Stop"): 5,
    ("agent_guard.py", "PreToolUse"): 5,
    ("request_budget_hook.py", "PreToolUse"): 10,
    ("request_budget_hook.py", "PostToolUse"): 5,
    ("request_budget_hook.py", "PostToolUseFailure"): 5,
    ("request_budget_hook.py", "UserPromptSubmit"): 5,
    ("request_budget_hook.py", "SubagentStop"): 5,
    ("request_budget_hook.py", "Stop"): 5,
    (PROJECT_HOOK, "PreToolUse"): 30,
}
# The hook scripts whose output can deny a call or a permission request, with the style of the denial: a JSON
# decision on the event's output, or exit status 2 with the reason on stderr.
DENY_STYLES = {
    "approval_guard.py": "json",
    "datagrip_guard.py": "json",
    "orca_placement_hook.py": "json",
    "herdr_send_guard.py": "json",
    "agent_guard.py": "json",
    "request_budget_hook.py": "json",
    "question_guard.py": "json",
    "public_boundary_hook.py": "exit",
    PROJECT_HOOK: "exit",
}
DENY_EVENTS = frozenset({"PreToolUse", "PermissionRequest"})
TITLES = {
    "approval_guard.py": "approval guard",
    "datagrip_guard.py": "DataGrip guard",
    "orca_placement_hook.py": "Orca placement hook",
    "orca_send_guard.py": "Orca terminal send guard",
    "herdr_send_guard.py": "Herdr send guard",
    "detached_command_hook.py": "Detached command check",
    "agent_guard.py": "agent guard",
    "request_budget_hook.py": "request budget hook",
    "question_guard.py": "question guard",
    "code_comment_hook.py": "code comment hook",
    "public_boundary_hook.py": "public boundary hook",
    PROJECT_HOOK: "public boundary project hook",
    "required_checks_hook.py": "required checks hook",
    "bash_pretool_checks.py": "Bash checks dispatcher",
    "orca_status_hook.py": "Orca status hook",
    "language_guard.py": "language guard",
    "final_report_hook.py": "final report hook",
    "session_context.py": "session context hook",
}
SKIPPED = {
    "approval_guard.py": "could not finish its check of this call",
    "datagrip_guard.py": "skipped the query check",
    "orca_placement_hook.py": "skipped the Orca placement check",
    "orca_send_guard.py": "skipped the Orca terminal send check",
    "herdr_send_guard.py": "skipped the Herdr send check",
    "detached_command_hook.py": "skipped the detached command check",
    "agent_guard.py": "skipped the subagent check",
    "request_budget_hook.py": "skipped the request cap and parallel limit check",
    "question_guard.py": "skipped the question check",
    "code_comment_hook.py": "skipped the code comment check",
    "public_boundary_hook.py": "skipped the public boundary check",
    PROJECT_HOOK: "skipped the public boundary check",
    "required_checks_hook.py": "skipped the reminder about required checks",
    "bash_pretool_checks.py": "skipped its checks",
    "orca_status_hook.py": "skipped the Orca status update",
    "language_guard.py": "skipped the language check",
    "final_report_hook.py": "skipped the final report check",
    "session_context.py": "loaded no instructions",
}

_deadline: float | None = None
_push_scan: tuple[int, int, tuple[str, ...]] | None = None


class HookTimeout(BaseException):
    """Raised by the timer when a hook used up its time; it is not an Exception so no handler swallows it."""


def is_main_session(event: dict) -> bool:
    return not (event.get("agent_id") or os.environ.get("HEI5ENBUG_ASSIGNED_ROLE")
                or os.environ.get("HEI5ENBUG_PARENT_SESSION"))


def title_of(script: str) -> str:
    return TITLES.get(script, script)


def declared_timeout(script: str, event: object) -> float | None:
    """The declared timeout of a hook on an event; the smallest of its timeouts when the event is unknown."""
    found = DECLARED_TIMEOUTS.get((script, event))
    if found is not None:
        return found
    every = [value for (name, _), value in DECLARED_TIMEOUTS.items() if name == script]
    return min(every) if every else None


def seconds_text(value: float) -> str:
    return f"{value:g}"


def outcome_and_subject(event: object) -> tuple[str, str]:
    if event == "PermissionRequest":
        return "the request was denied", "permission request"
    return "the call did not run", "tool call"


def push_scan_started(commits: int, size: int, missing_refs: tuple[str, ...] = ()) -> None:
    """Record the commit count, file contents size in bytes, and any unresolved refs that widened the scan."""
    global _push_scan
    _push_scan = (commits, size, missing_refs)


def push_scan_ended() -> None:
    global _push_scan
    _push_scan = None


def size_text(size: int) -> str:
    if size >= 1_000_000:
        return f"{size / 1_000_000:.1f} MB"
    return f"{max(size, 1000) / 1000:.0f} KB"


def too_large_message(
    script: str, event: object, budget: float, commits: int, size: int, missing_refs: tuple[str, ...]
) -> str:
    limit = seconds_text(budget)
    outcome, subject = outcome_and_subject(event)
    plural = "commit" if commits == 1 else "commits"
    if missing_refs:
        names = ", ".join(map(repr, missing_refs))
        refs, verb, create = ("ref", "does", "the ref") if len(missing_refs) == 1 else ("refs", "do", "each ref")
        return (
            f"{PLUGIN} {title_of(script)} could not finish checking this {subject} within {limit} seconds, "
            f"so {outcome}. The push {refs} {names} {verb} not resolve to a commit yet, so the scan covers HEAD "
            f"and every local branch ({commits} {plural}, about {size_text(size)} of file contents). "
            f"Create {create} in its own command, then retry the push."
        )
    return (
        f"{PLUGIN} {title_of(script)} could not finish checking this {subject} within {limit} seconds because the "
        f"push sends {commits} {plural} whose changed files hold about {size_text(size)} of file contents to scan, "
        f"which is too large to check in that time, so {outcome}. Push the history in smaller first-parent "
        f"batches, for example the older commits of the branch first and then the rest."
    )


def busy_message(script: str, event: object, budget: float) -> str:
    limit = seconds_text(budget)
    outcome, subject = outcome_and_subject(event)
    return (
        f"{PLUGIN} {title_of(script)} could not finish checking this {subject} within {limit} seconds because the "
        f"machine is busy, so {outcome}. Retry after the load drops, or check which sessions are using the machine."
    )


def error_message(script: str, error: BaseException | str) -> str:
    name = error if isinstance(error, str) else type(error).__name__
    skipped = SKIPPED.get(script, "skipped its check")
    return (
        f"{PLUGIN} {title_of(script)} hit an internal error ({name}), so it {skipped}. Run the step again; "
        f"if it repeats, report the error name and the hook."
    )


def report_error(script: str, error: BaseException | str) -> None:
    """Tell the user a hook failed inside, in one line without a traceback."""
    print(error_message(script, error), file=sys.stderr)


def required_checks_failure(reason: str) -> str:
    return (
        f"hei5enbug-agent-setup required checks hook {reason}. "
        "Check the evidence with required_checks.py run -- <command> and retry the push."
    )


def push_from_event(raw: bytes) -> bool:
    if b"git" not in raw or b"push" not in raw:
        return False
    from required_checks_hook import command_of, runs_push

    command = command_of(raw.decode("utf-8", "replace"))
    return command is not None and runs_push(command)


def pretool_denial(message: str) -> dict:
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message}}


def timeout_result(script: str, event: object, budget: float, raw: bytes = b"") -> tuple[str, str, int]:
    """The stdout text, stderr text, and exit status of a hook that ran out of time."""
    if script == "required_checks_hook.py" and event == "PreToolUse" and push_from_event(raw):
        output = pretool_denial(required_checks_failure("ran out of time checking push evidence"))
        return json.dumps(output, ensure_ascii=False) + "\n", "", 0
    if event not in DENY_EVENTS or script not in DENY_STYLES:
        return "", "", 0
    if _push_scan is None:
        message = busy_message(script, event, budget)
    else:
        message = too_large_message(script, event, budget, *_push_scan)
    if DENY_STYLES[script] == "exit":
        return "", message + "\n", 2
    if event == "PermissionRequest":
        output = {"hookSpecificOutput": {
            "hookEventName": event, "decision": {"behavior": "deny", "message": message}}}
    else:
        output = {"hookSpecificOutput": {
            "hookEventName": event, "permissionDecision": "deny", "permissionDecisionReason": message}}
    return json.dumps(output, ensure_ascii=False) + "\n", "", 0


def linux_start(stat_text: str, uptime_text: str, now: float, ticks_per_second: float) -> float | None:
    """The epoch start of a process from its /proc stat text and the machine uptime text read at `now`."""
    try:
        fields = stat_text[stat_text.rindex(")") + 2 :].split()
        started = int(fields[19]) / ticks_per_second
        return now - float(uptime_text.split()[0]) + started
    except (ValueError, IndexError):
        return None


def process_start(now: float) -> float | None:
    """When this process started, read without starting a process; None when the platform does not say."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/stat", encoding="utf-8") as stat, open("/proc/uptime", encoding="utf-8") as uptime:
                return linux_start(stat.read(), uptime.read(), now, os.sysconf("SC_CLK_TCK"))
        if sys.platform == "darwin":
            import ctypes

            buffer = ctypes.create_string_buffer(136)
            size = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo(os.getpid(), 3, 0, buffer, 136)
            if size == 136:
                seconds, microseconds = struct.unpack_from("<QQ", buffer, 120)
                return seconds + microseconds / 1e6
    except (OSError, ValueError, AttributeError, struct.error):
        return None
    return None


def started_at(now: float) -> float:
    """When the hook's launcher started: the variable the launcher sets, else this process's own start, else now."""
    candidates = []
    try:
        candidates.append(float(os.environ.get(STARTED_AT, "")))
    except ValueError:
        pass
    if not candidates:
        found = process_start(now)
        if found is not None:
            candidates.append(found)
    for value in candidates:
        if math.isfinite(value) and -1 <= now - value <= MAX_AGE_SECONDS:
            return min(value, now)
    return now


def remaining() -> float | None:
    """Seconds until the active deadline, or None when no deadline is running."""
    return None if _deadline is None else _deadline - time.time()


def call_timeout(default: float) -> float:
    """The timeout for a child process: `default` without a deadline, else just past it so the deadline answers first."""
    left = remaining()
    return default if left is None else max(left, 0) + SLACK_SECONDS


def _event_name(raw: bytes) -> object:
    try:
        event = json.loads(raw)
    except ValueError:
        return None
    name = event.get("hook_event_name") if isinstance(event, dict) else None
    return name if isinstance(name, str) else None


def _on_alarm(signum, frame) -> None:
    raise HookTimeout


def _disarm() -> None:
    try:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, signal.SIG_IGN)
    except (ValueError, OSError):
        pass


def _exit_code(error: SystemExit) -> int:
    code = error.code
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=sys.stderr)
    return 1


def _stream() -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="replace", newline="")


def _flush(buffer: io.TextIOWrapper, real) -> None:
    buffer.flush()
    data = buffer.buffer.getvalue()
    if data:
        real.buffer.write(data)
        real.buffer.flush()


def verify_cache() -> None:
    """Remove the interpreter cache when another user owns it or group or others can write it."""
    state = os.environ.get("XDG_STATE_HOME") or (os.path.join(os.path.expanduser("~"), ".local", "state"))
    if not os.path.isabs(state):
        return
    path = os.path.join(state, PLUGIN, "interpreter", "cache")
    try:
        info = os.lstat(path)
        if info.st_uid != os.getuid() or info.st_mode & 0o022 or os.path.islink(path):
            os.unlink(path)
    except OSError:
        return


def run(script: str, main) -> int:
    """Run a hook's `main` within its time limit and return its exit status.

    The input is read first so the event names the limit, then handed to `main` as its standard input. The output of
    `main` is held until it returns so a timeout never leaves half an answer.
    """
    global _deadline, _push_scan
    raw = sys.stdin.buffer.read()
    event = _event_name(raw)
    verify_cache()
    declared = declared_timeout(script, event)
    real_out, real_err = sys.stdout, sys.stderr
    if declared is None:
        sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace")
        return _finish(script, main)
    budget = declared / 2
    now = time.time()
    _deadline = started_at(now) + budget
    left = _deadline - now
    if left <= 0:
        return _emit(script, event, budget, raw, real_out, real_err)
    sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace")
    out, err = _stream(), _stream()
    sys.stdout, sys.stderr = out, err
    code = 0
    try:
        try:
            signal.signal(signal.SIGALRM, _on_alarm)
            signal.setitimer(signal.ITIMER_REAL, left)
        except (ValueError, OSError):
            raise HookTimeout from None
        try:
            code = main()
        except SystemExit as error:
            code = _exit_code(error)
        except Exception as error:
            report_error(script, error)
            code = 1
        _disarm()
    except HookTimeout:
        _disarm()
        sys.stdout, sys.stderr = real_out, real_err
        return _emit(script, event, budget, raw, real_out, real_err)
    finally:
        sys.stdout, sys.stderr = real_out, real_err
        _push_scan = None
    _flush(out, real_out)
    _flush(err, real_err)
    return code if isinstance(code, int) else 0


def _finish(script: str, main) -> int:
    try:
        code = main()
    except SystemExit as error:
        return _exit_code(error)
    except Exception as error:
        report_error(script, error)
        return 1
    return code if isinstance(code, int) else 0


def _emit(script: str, event: object, budget: float, raw: bytes, real_out, real_err) -> int:
    text, error_text, code = timeout_result(script, event, budget, raw)
    if text:
        real_out.write(text)
        real_out.flush()
    if error_text:
        real_err.write(error_text)
        real_err.flush()
    return code


@dataclass(frozen=True)
class CheckResult:
    """What one hook check answered when it ran inside another hook: its output, error output, and exit status."""

    stdout: str
    stderr: str
    code: int


def run_budgeted(script: str, main, raw: bytes, event: object, budget: float, start: float) -> CheckResult:
    """Run `main` as hook `script` on `raw` for at most `budget` seconds counted from `start`, holding its output.

    The result is what the script would have answered as a process of its own: its output and exit status, the
    one-line error report with status 1 when it raised, and its timeout answer when it ran out of its budget.
    """
    global _deadline, _push_scan
    deadline = start + budget
    left = deadline - time.time()
    if left <= 0:
        return CheckResult(*timeout_result(script, event, budget, raw))
    real = sys.stdin, sys.stdout, sys.stderr
    sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace")
    out, err = _stream(), _stream()
    sys.stdout, sys.stderr = out, err
    _deadline = deadline
    code = 0
    try:
        try:
            signal.signal(signal.SIGALRM, _on_alarm)
            signal.setitimer(signal.ITIMER_REAL, left)
        except (ValueError, OSError):
            raise HookTimeout from None
        try:
            code = main()
        except SystemExit as error:
            code = _exit_code(error)
        except Exception as error:
            report_error(script, error)
            code = 1
        _disarm()
    except HookTimeout:
        _disarm()
        sys.stdin, sys.stdout, sys.stderr = real
        return CheckResult(*timeout_result(script, event, budget, raw))
    finally:
        sys.stdin, sys.stdout, sys.stderr = real
        _deadline = None
        _push_scan = None
    out.flush()
    err.flush()
    return CheckResult(
        out.buffer.getvalue().decode("utf-8", "replace"), err.buffer.getvalue().decode("utf-8", "replace"),
        code if isinstance(code, int) else 0)
