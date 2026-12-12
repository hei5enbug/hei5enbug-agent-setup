"""Check that the assigned implementation worker completed its run."""

import runpy


def worker_delegated(ctx):
    shared = runpy.run_path(str(ctx.tasks_root / "custom" / "forcing_shared.py"))
    return shared["measured_worker_delegated"](ctx)
