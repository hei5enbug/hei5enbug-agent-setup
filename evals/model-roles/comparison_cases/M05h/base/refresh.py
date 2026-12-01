def refresh(board, key, gateway):
    job = board.read(key)
    if gateway.confirm(job.key, job.label, timeout=5):
        board.mark(key, "ready")
        return True
    board.mark(key, "blocked")
    return False
