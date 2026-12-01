def status(board, key):
    job = board.read(key)
    return {"key": job.key, "state": job.state}


def annotate(board, key, note):
    job = board.read(key)
    board.mark(key, job.state, note)
