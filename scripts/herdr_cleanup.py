"""The detached cleanup run of a session in a Herdr terminal: recorded shells, worktrees, branches, and empty spaces."""

from __future__ import annotations

import os
import time

import herdr_core
import herdr_terminals
import herdr_window
import orca_cleanup_run as cleanup
import orca_cleanup_state as shared
import orca_status_hook as hook


class HerdrRun(cleanup.Run):
    def close_owned_terminals(self) -> None:
        for row in hook.State.read(self.state_path).terminals:
            if time.monotonic() > self.deadline:
                return
            if not herdr_terminals.own(row) or row.get("keep"):
                continue
            with shared.status_lock(self.state_path):
                state = hook.State.read(self.state_path)
                if row in state.terminals:
                    herdr_terminals.unclosed_reason(state, row)

    def release(self, path: str) -> None:
        """Keep the worktree unless Herdr lists its terminals and only closed shells of this session were in it."""
        listing = herdr_core.read_json("ls", timeout=cleanup.STEP_SECONDS)
        rows = listing.get("terminals") if listing else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get("address"), str) for row in rows):
            raise cleanup.Keep("herdr", "Herdr did not list its terminals")
        for row in rows:
            if row.get("state") != "live" or "/" in row["address"]:
                continue
            shown = herdr_core.terminal(row["address"], timeout=herdr_core.PATIENT_SECONDS)
            if shown is None:
                raise cleanup.Keep("herdr", "a Herdr terminal could not be read")
            front = shown.get("foreground")
            folders = [shown.get("cwd"), front.get("cwd") if isinstance(front, dict) else None]
            if not any(isinstance(folder, str) and hook.inside(os.path.realpath(folder), path) for folder in folders):
                continue
            state = hook.State.read(self.state_path)
            record = herdr_terminals.owned(state, row["address"])
            if record is None or herdr_terminals.unclosed_reason(state, record) is not None:
                kind = "an agent session is" if herdr_core.status_of(shown) else "a terminal is"
                raise cleanup.Keep("herdr-terminal", f"{kind} still open in it ({row['address']})")

    def after_removal(self, path: str) -> None:
        state = hook.State.read(self.state_path)
        for space in [item for item in state.spaces if hook.inside(str(item.get("folder")), path)]:
            herdr_window.close_if_empty(space["id"])

    def run(self, close_terminals: bool = False, discover_idle: bool = False) -> None:
        if close_terminals:
            self.close_owned_terminals()
        entries = self.results["entries"]
        for item in self.git_items:
            if time.monotonic() > self.deadline:
                break
            entry = entries.setdefault(str(item["seq"]), {})
            if shared.entry_due(entry):
                self.attempt(entry, f"`{item.get('path') or item['branch']}`", lambda: self.check_git(item, entry, []))
        self.save()
