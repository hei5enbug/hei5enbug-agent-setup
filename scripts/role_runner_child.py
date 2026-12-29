from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from plugin_toggles import OFF_VALUES, variable_name
from role_runner_config import ASSIGNED_ROLE_ENV, EXIT_RUN, MCP_SERVER_NAME, PARENT_SESSION_ENV, QA_SERVERS_ENV, REMOTE_MAILBOX_ENV, RunnerError
from role_runner_remote_client import KILL_GRACE_SECONDS, group_exists, launch_lock
from role_runner_scratch import scratch_environment

STDOUT_TAIL_LIMIT = 500
PIPE_DRAIN_SECONDS = 5
GUARD_SWITCHES = tuple(variable_name("approval_guard", host) for host in ("codex", "claude"))
TERMINAL_VARIABLES = ("ORCA_TERMINAL_HANDLE", "HC_TERMINAL_ID")
MODEL_UNAVAILABLE = re.compile(
    r"\b(?:model_not_found|model_unavailable|(?:unknown|unavailable) model)\b"
    r"|\bmodel(?: ['\"`]?(?:claude|gpt)-[^\s'\"`]+['\"`]?)? "
    r"(?:(?:(?:is|was) )?(?:unavailable|unknown|missing|not (?:available|supported|found|accessible))|does not exist)\b"
    r"|\bselected model \([^\r\n)]+\)\. It may not exist\b",
    re.IGNORECASE,
)


def host_run_error(message: str, detail: str) -> RunnerError:
    evidence = {"error": message, "model_unavailable": True} if MODEL_UNAVAILABLE.search(detail) else None
    return RunnerError(EXIT_RUN, message, evidence)


def parent_session(environ) -> str | None:
    """Return the session the approval guard treats as the child's parent: the inherited value, else this session's own."""
    existing = environ.get(PARENT_SESSION_ENV)
    if existing:
        return existing
    claude_id = environ.get("CLAUDE_CODE_SESSION_ID")
    if environ.get("CLAUDECODE") and claude_id:
        return f"claude:{claude_id}"
    codex_id = environ.get("CODEX_SESSION_ID") or environ.get("CODEX_THREAD_ID")
    if codex_id:
        return f"codex:{codex_id}"
    return None


def guard_switch_off(host: str, environment) -> tuple[str, str] | None:
    """Return the host's approval guard switch and its value when the environment turns the guard off, else None."""
    variable = variable_name("approval_guard", host)
    value = environment.get(variable, "")
    return (variable, value) if value.strip().casefold() in OFF_VALUES else None


def child_environment(marker: str, scratch: Path | None = None, extra: dict | None = None) -> dict:
    """Return the environment of a child: this one without the approval guard switches, so the guard runs in every child,
    and without this session's Orca or Herdr terminal, so the child never acts on the parent's tab."""
    inherited = {key: value for key, value in os.environ.items() if key not in (*GUARD_SWITCHES, *TERMINAL_VARIABLES, QA_SERVERS_ENV)}
    environment = {**inherited, **(scratch_environment(scratch) if scratch is not None else {}), **(extra or {})}
    environment[ASSIGNED_ROLE_ENV] = marker
    parent = parent_session(environment)
    if parent is not None:
        environment[PARENT_SESSION_ENV] = parent
    return environment


def kill_group(pid: int) -> None:
    """Kill the process group the runner started for a child; one that already exited, even unreaped, is left alone."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def signal_in_session(pid: int, session: int, sent: int) -> bool:
    try:
        if type(pid) is int and pid > 1 and os.getsid(pid) == session:
            os.kill(pid, sent)
            return True
    except (ProcessLookupError, PermissionError):
        pass
    return False


def kill_local_groups(child_pid: int, extra_env: dict | None) -> None:
    folder = (extra_env or {}).get(REMOTE_MAILBOX_ENV)
    if not folder:
        return
    mailbox = Path(folder)
    groups = {}
    with launch_lock(mailbox):
        (mailbox / "closed").touch()
        for active in (mailbox / "state").glob("*.active.json"):
            try:
                state = json.loads(active.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(state, dict):
                continue
            pgid = state.get("pgid")
            if type(pgid) is not int or pgid <= 1:
                continue
            groups[active] = None
            client_signalled = signal_in_session(state.get("client_pid"), child_pid, signal.SIGTERM)
            try:
                if os.getsid(pgid) == child_pid:
                    kill_group(pgid)
                    groups[active] = pgid
            except ProcessLookupError:
                if client_signalled:
                    groups[active] = pgid
            except PermissionError:
                continue
    deadline = time.monotonic() + KILL_GRACE_SECONDS
    while groups and time.monotonic() < deadline:
        groups = {path: pgid for path, pgid in groups.items() if path.exists() and (pgid is None or group_exists(pgid))}
        if groups:
            time.sleep(0.05)


def feed_stdin(stream, prompt: str) -> None:
    """Write the prompt to the child and close its stdin; a child that stops reading ends the write quietly."""
    try:
        stream.write(prompt)
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def read_stdout(stream, lines: list[str], on_line: Callable[[str], None] | None) -> None:
    """Keep every stdout line of the child and hand each to on_line as it arrives; a failing callback never stops the read."""
    for line in stream:
        lines.append(line)
        if on_line is not None:
            try:
                on_line(line)
            except Exception:  # noqa: BLE001 - progress reporting must not end the run
                pass


def read_stderr(stream, chunks: list[str]) -> None:
    chunks.append(stream.read())


def close_pipes(child: subprocess.Popen, threads: list[threading.Thread]) -> None:
    """Close the child's pipes once no thread is still reading them."""
    if any(thread.is_alive() for thread in threads):
        return
    for stream in (child.stdout, child.stderr):
        try:
            stream.close()
        except OSError:
            pass


def run_child(
    marker: str, command: list[str], prompt: str, cwd: str, timeout: int, scratch: Path | None = None,
    on_line: Callable[[str], None] | None = None, extra_env: dict | None = None,
) -> str:
    environment = child_environment(marker, scratch, extra_env)
    try:
        child = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", cwd=cwd, env=environment, start_new_session=True,
        )
    except OSError as error:
        message = f"Cannot start {command[0]}: {error}"
        raise RunnerError(EXIT_RUN, message, {"error": message, "start_failed": True}) from error
    lines: list[str] = []
    errors: list[str] = []
    threads = [
        threading.Thread(target=feed_stdin, args=(child.stdin, prompt), daemon=True),
        threading.Thread(target=read_stdout, args=(child.stdout, lines, on_line), daemon=True),
        threading.Thread(target=read_stderr, args=(child.stderr, errors), daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    try:
        child.wait(timeout=timeout)
        for thread in threads:
            thread.join(max(deadline - time.monotonic(), 0))
        expired = any(thread.is_alive() for thread in threads)
    except subprocess.TimeoutExpired:
        expired = True
    if expired:
        kill_local_groups(child.pid, extra_env)
        kill_group(child.pid)
        child.wait()
        for thread in threads:
            thread.join(PIPE_DRAIN_SECONDS)
        close_pipes(child, threads)
        raise RunnerError(EXIT_RUN, f"{command[0]} exceeded the {timeout} second timeout") from None
    close_pipes(child, threads)
    stdout, stderr = "".join(lines), "".join(errors)
    if child.returncode != 0:
        kill_local_groups(child.pid, extra_env)
        tail = stderr.strip()[-2000:]
        output = stdout.strip()[-STDOUT_TAIL_LIMIT:]
        detail = f"{tail} | stdout: {output}" if tail and output else tail or output
        raise host_run_error(f"{command[0]} exited with {child.returncode}: {detail}", detail)
    return stdout


# A placeholder for each transport the runner can disable: a plugin's server has no transport entry in the
# configuration file, so `enabled=false` alone leaves an entry Codex rejects as an invalid transport.
MCP_PLACEHOLDERS = {"stdio": ("command", "hei5enbug-mcp-disabled"), "streamable_http": ("url", "https://mcp-disabled.invalid/")}


def mcp_listing(marker: str, flags: list[str], cwd: str, timeout: int) -> list:
    """Return `codex mcp list --json` under the given overrides; a failure reports no listing output or stderr."""
    try:
        servers = json.loads(run_child(marker, ["codex", *flags, "mcp", "list", "--json"], "", cwd, timeout))
    except RunnerError as error:
        message = "Cannot list the Codex MCP servers to turn them off"
        flags = {key: True for key in ("start_failed", "model_unavailable") if error.evidence.get(key) is True}
        raise RunnerError(EXIT_RUN, message, {**flags, "error": message}) from error
    except json.JSONDecodeError as error:
        raise RunnerError(EXIT_RUN, "The Codex MCP server list is not JSON, so the servers cannot be turned off") from error
    if not isinstance(servers, list):
        raise RunnerError(EXIT_RUN, "The Codex MCP server list is not a list, so the servers cannot be turned off")
    return servers


def mcp_off_flags(server: object) -> list[str]:
    """Return the overrides that disable one listed server with a placeholder of its transport type."""
    name = server.get("name") if isinstance(server, dict) else None
    if not isinstance(name, str) or not MCP_SERVER_NAME.fullmatch(name):
        raise RunnerError(EXIT_RUN, f"The Codex MCP server name {name!r} cannot be turned off safely")
    transport = server.get("transport")
    placeholder = MCP_PLACEHOLDERS.get(transport.get("type")) if isinstance(transport, dict) else None
    if placeholder is None:
        raise RunnerError(EXIT_RUN, f"The Codex MCP server {name!r} uses a transport the runner cannot turn off safely")
    key, value = placeholder
    return ["-c", f"mcp_servers.{name}.enabled=false", "-c", f'mcp_servers.{name}.{key}="{value}"']


def is_kept(server: object, keep: tuple[str, ...]) -> bool:
    return isinstance(server, dict) and server.get("name") in keep


def codex_mcp_off(marker: str, cwd: str, timeout: int, keep: tuple[str, ...] = ()) -> list[str]:
    """List the Codex MCP servers with the child's environment, return overrides that disable each one except the kept
    names, and check under the same overrides that every listed server not kept is disabled before any child starts."""
    servers = mcp_listing(marker, [], cwd, timeout)
    off = [server for server in servers if not is_kept(server, keep)]
    flags = [flag for server in off for flag in mcp_off_flags(server)]
    if not flags:
        return flags
    names = {server["name"] for server in off}
    checked = mcp_listing(marker, flags, cwd, timeout)
    still_on = any(not isinstance(server, dict) or server.get("enabled") is not False for server in checked
                   if not is_kept(server, keep))
    if still_on or not names <= {server.get("name") for server in checked}:
        raise RunnerError(EXIT_RUN, "A Codex MCP server stays enabled under the disabling overrides")
    return flags
