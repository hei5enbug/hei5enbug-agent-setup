from dataclasses import replace

from policy import source_rules


def refresh(board, key, gateway):
    with board.gate:
        job = board.jobs.get(key)
        if job is None:
            return False
        rule = source_rules(job.source)
        if job.state not in ("queued", "blocked"):
            return False
        board.jobs[key] = replace(job, state="checking")
        fast_reply = None
        if rule.check_existing:
            try:
                fast_reply = gateway.find_confirmation(job.key, job.generation, timeout=rule.lookup_seconds)
            except TimeoutError:
                pass

    if fast_reply is None:
        try:
            accepted = gateway.confirm(job.key, job.label, timeout=rule.confirm_seconds)
        except (ConnectionError, TimeoutError):
            _complete(board, job, "blocked")
            return False
    else:
        accepted = fast_reply

    return _complete(board, job, "ready" if accepted else "blocked") and accepted


def _complete(board, request, state):
    with board.gate:
        current = board.jobs.get(request.key)
        if current is None:
            return False
        board.jobs[request.key] = replace(current, state=state)
    return True
