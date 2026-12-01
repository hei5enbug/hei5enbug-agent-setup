def _render(job):
    return {
        "key": job.key,
        "label": job.label,
        "state": job.state,
        "note": job.note,
        "generation": job.generation,
        "source": job.source,
    }


def status(board, key):
    return _render(board.read(key))


def annotate(board, key, note, *, timeout=0.05):
    """Return false if the status board cannot be updated within the caller's budget."""
    return board.annotate(key, note, timeout=timeout)


def list_status(board, *, state=None, page=1, size=20):
    if page < 1 or size < 1:
        raise ValueError("page and size must be positive")
    size = min(size, 100)
    jobs = board.snapshot(state=state)
    start = (page - 1) * size
    return {
        "items": [_render(job) for job in jobs[start:start + size]],
        "next_page": page + 1 if start + size < len(jobs) else None,
        "total": len(jobs),
    }


def requeue(board, key, label):
    """Replace the job; any outstanding refresh belongs to the old generation."""
    return _render(board.add(key, label, source="operator"))
