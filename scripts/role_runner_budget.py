"""The role runner's share of the request budget: each assignment and result pair is admitted as one delegated run.

A pair past a cap is denied. A pair past the user's parallel limit waits for a slot in the shared request.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable

import request_budget
from role_runner_child import parent_session
from role_runner_config import Run

SLOT_CHECK_SECONDS = 0.2
LIMIT_MARKER = request_budget.LIMIT_MARKER


def run_kind(run: Run) -> str:
    return request_budget.ROLE_PREFIX + (run.agent or run.role or run.capability or run.target)


class Gate:
    def __init__(self, run: Run, who: tuple[str, str] | None = None) -> None:
        self.kind = run_kind(run)
        self.who = request_budget.identity_from_text(parent_session(os.environ)) if who is None else who
        self.condition = threading.Condition()

    def acquire(self, run_id: str, on_wait: Callable[[], None] | None = None) -> str | None:
        """Admit a pair when a slot opens, or return the request cap denial."""
        if self.who is None:
            return None
        with self.condition:
            while True:
                reason = request_budget.admit(self.who, self.kind, run_id, pid=os.getpid())
                if reason is None or not reason.startswith(LIMIT_MARKER):
                    return reason
                if on_wait is not None:
                    on_wait()
                    on_wait = None
                self.condition.wait(timeout=SLOT_CHECK_SECONDS)

    def release(self, run_id: str, ok: bool) -> None:
        if self.who is None:
            return
        with self.condition:
            request_budget.finish(self.who, self.kind, run_id, ok=ok)
            self.condition.notify_all()
