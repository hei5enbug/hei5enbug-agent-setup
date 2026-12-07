from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from typing import Callable

import refresh_core as core
from refresh_claude_update import UPDATE_TIMEOUT, short_detail
from refresh_process import codex_version


@dataclass(frozen=True)
class UpdateSystem:
    executable: Callable[[str], str] = field(default_factory=lambda: core.executable)
    run: Callable[..., subprocess.CompletedProcess[str]] = field(default_factory=lambda: core.run)


def skipped() -> dict:
    return {"status": "skipped", "before": None, "after": None, "reason": "codex_missing"}


def update_context(context: dict, step: dict | None) -> None:
    context["codex_cli"] = step
    try:
        core.executable("codex")
    except core.RefreshError:
        context["codex_cli"] = step or skipped()


def run_codex_update(system: UpdateSystem | None = None, *, gate: Callable[[], core.RefreshError | None] | None = None) -> dict | None:
    """Return the CLI update result, or None when the gate defers it."""
    system = system or UpdateSystem()

    def release() -> str | None:
        try:
            cli = system.executable("codex")
            return codex_version(system.run([cli, "--version"]).stdout)
        except core.RefreshError:
            return None

    try:
        cli = system.executable("codex")
    except core.RefreshError:
        return skipped()
    before = release()
    failure: dict = {}
    if gate is not None and gate():
        return None
    try:
        result = system.run([cli, "update"], timeout=UPDATE_TIMEOUT, check=False)
        if result.returncode:
            failure = {"exit_status": result.returncode, "detail": short_detail(result.stderr or result.stdout)}
    except core.RefreshError as error:
        failure = {"exit_status": None, "detail": error.message}
    after = release()
    status = "failed" if failure else "updated" if before and after and before != after else "current"
    return {"status": status, "before": before, "after": after, **failure}


def attach_codex_update(entry: dict, step: dict | None) -> dict:
    if step is None:
        return entry
    entry["codex_cli"] = step
    if step["status"] == "failed":
        status = "" if step["exit_status"] is None else f" (exit status {step['exit_status']})"
        warning = {"code": "codex_update_failed", "message": f"codex update failed{status}: {step['detail']}"}
        entry["warnings"] = [*entry.get("warnings", []), warning]
    return entry
