import replay


def refresh(board, key, gateway):
    with board.view(key) as job:
        if job is None or job.state not in ("queued", "blocked"):
            return False
        existing = replay.lookup(job, gateway)
    if existing is None:
        try:
            accepted = gateway.confirm(job.key, job.label, timeout=5)
        except (ConnectionError, TimeoutError):
            board.apply(job, "blocked")
            return False
    else:
        accepted = existing
    return board.apply(job, "ready" if accepted else "blocked") and accepted
