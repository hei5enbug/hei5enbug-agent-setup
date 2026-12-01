def active_jobs(reply):
    if reply.exit_code:
        raise RuntimeError("inventory failed")
    return tuple(line for line in reply.stdout.splitlines() if line)
