class ProbeInterrupted(Exception):
    pass


class SourceUnavailable(Exception):
    pass


def wait_for_status(probe, timeout, clock, sleep, interval=1):
    deadline = clock() + timeout
    missed = 0
    while clock() < deadline:
        try:
            state = probe(deadline - clock())
        except ProbeInterrupted:
            missed += 1
            if missed == 3:
                raise
        else:
            if state != "pending":
                return state
        sleep(interval)
    return "timed-out"
