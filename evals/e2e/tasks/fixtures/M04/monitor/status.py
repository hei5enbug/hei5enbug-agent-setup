class ProbeInterrupted(Exception):
    pass


def wait_for_status(probe, clock, sleep, timeout, interval=1):
    deadline = clock() + timeout
    interruptions = 0
    while clock() < deadline:
        try:
            status = probe()
        except ProbeInterrupted:
            interruptions += 1
            if interruptions == 3:
                return "timed-out"
            status = "pending"
        if status != "pending":
            return status
        sleep(interval)
    return "timed-out"
