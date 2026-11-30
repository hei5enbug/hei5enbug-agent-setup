def resume_pending(pending, approve, runner):
    return runner(pending["job"], pending["attempt"])
