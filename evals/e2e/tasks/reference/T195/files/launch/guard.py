def start_approved(job, attempt, approve, runner):
    try:
        allowed = approve(job, attempt)
    except Exception:
        return False
    if not allowed:
        return False
    return runner(job, attempt)
