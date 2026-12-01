class ProbeInterrupted(Exception):
    pass


class SourceUnavailable(Exception):
    pass


def wait_for_status(probe, timeout, clock, sleep, interval=1):
    return wait_until(probe, clock() + timeout, clock, sleep, interval)


def wait_until(probe, deadline, clock, sleep, interval):
    while (remaining := deadline - clock()) > 0:
        try:
            state = probe(remaining)
        except ProbeInterrupted:
            state = "pending"
        remaining = deadline - clock()
        if remaining <= 0:
            break
        if state != "pending":
            return state
        sleep(min(interval, remaining))
    return "timed-out"
