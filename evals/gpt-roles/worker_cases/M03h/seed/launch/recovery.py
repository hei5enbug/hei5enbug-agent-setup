def resume(dispatch, job, attempt, active_attempt):
    if attempt != active_attempt:
        return False
    return dispatch.start(job, attempt)
