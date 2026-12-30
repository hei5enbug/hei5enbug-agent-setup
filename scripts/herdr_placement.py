"""The agent sessions that a command starts through `hc run` or `herdr-app do`, and why one may not start."""

from __future__ import annotations

from collections.abc import Iterable

import herdr_command
import orca_session_model

UNREADABLE = (
    "Blocked: this command starts a Herdr terminal whose program cannot be read, from an option before the program that this "
    "check does not know or from a template without a readable `command`. Start `claude` or `codex` directly with "
    "`hc run --bg --name <name> --cwd <folder> <host command> \"<brief>\"`."
)
INFORMATIONAL = frozenset({"--version", "-v", "-V", "--help", "-h"})
MANAGEMENT = {
    "claude": frozenset({"agents", "auth", "config", "doctor", "install", "mcp", "plugin", "plugins", "setup-token", "update"}),
    "codex": frozenset({"app-server", "completion", "debug", "doctor", "features", "login", "logout", "mcp", "mcp-server",
                        "plugin", "queue", "sandbox", "update"}),
}


def starts_session(words: list[str]) -> bool:
    """Whether a command line that runs `claude` or `codex` starts an agent, not a version, help, or management command."""
    from orca_placement_hook import agent_index

    index = agent_index(words)
    if index is None:
        return False
    program, arguments = words[index].rsplit("/", 1)[-1], words[index + 1:]
    return not (set(arguments[:1]) & INFORMATIONAL or set(arguments[:1]) & MANAGEMENT[program])


def effort_of(words: list[str]) -> str | None:
    from orca_placement_hook import option_after

    if effort := option_after(words, "--effort"):
        return effort
    values = [value for flag, value in zip(words, words[1:]) if flag in ("-c", "--config")]
    return next((value.partition("=")[2] for value in values if value.startswith("model_reasoning_effort=")), None)


def launches(command: str) -> tuple[list[tuple[str | None, str | None, str | None]], bool]:
    """The machine, model, and effort of each session the command starts, and whether a call could not be read."""
    from orca_placement_hook import agent_command_model
    from required_checks_hook import segments_of

    found, unreadable = [], False
    for call, _ in herdr_command.calls(command):
        if call.program == "hc" and call.action != "run":
            continue
        if not call.readable:
            unreadable = True
            continue
        words = list(call.command or ())
        commands = segments_of(words[2]) if words[:2] == ["sh", "-c"] and len(words) == 3 else [words]
        found.extend((call.machine, agent_command_model(line), effort_of(line)) for line in commands if starts_session(line))
    return found, unreadable


def remote_memory_denial(machines: Iterable[str]) -> str | None:
    """Why a session may not start on another machine; a machine whose memory cannot be read passes, as a paired environment does."""
    import herdr_machines
    import orca_placement_memory

    threshold = orca_placement_memory.memory_threshold_mb()
    for machine in machines if threshold else ():
        available = herdr_machines.reading(machine, seconds=orca_placement_memory.HERDR_SECONDS).get("available_mib")
        if available is not None and available < threshold:
            return (f"Blocked: {machine} has {available} MB of memory available, below the {threshold} MB threshold. "
                    f"{orca_placement_memory.BLOCKED_TASK_GUIDANCE}")
    return None


def denial(command: str, event: dict, low_memory: str) -> str | None:
    import orca_placement_memory

    found, unreadable = launches(command)
    if unreadable:
        return UNREADABLE
    if not found:
        return None
    if reason := orca_session_model.denial([model for _, model, _ in found], event, herdr=True):
        return reason
    if any(effort is None for _, _, effort in found):
        return orca_session_model.reason("names no effort", herdr=True)
    if reason := remote_memory_denial(dict.fromkeys(machine for machine, _, _ in found if machine is not None)):
        return reason
    return orca_placement_memory.memory_reason([("local", "")] if any(machine is None for machine, _, _ in found) else [], low_memory)
