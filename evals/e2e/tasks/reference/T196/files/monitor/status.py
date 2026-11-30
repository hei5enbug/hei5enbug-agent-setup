class ProbeInterrupted(Exception):
    pass


def wait_for_status(probe, clock, sleep, timeout, interval=1):
    deadline = clock() + timeout
    while clock() < deadline:
        try:
            status = probe()
        except ProbeInterrupted:
            status = "pending"
        if status != "pending":
            return status
        remaining = deadline - clock()
        if remaining > 0:
            sleep(min(interval, remaining))
    return "timed-out"
