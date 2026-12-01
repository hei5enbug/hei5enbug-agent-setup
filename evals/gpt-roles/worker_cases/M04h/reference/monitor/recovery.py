from functools import partial

from monitor.status import SourceUnavailable, wait_until
from monitor.transport import read_status


def restore(primary, backup, timeout, clock, sleep, interval=1):
    deadline = clock() + timeout
    try:
        return wait_until(partial(read_status, primary), deadline, clock, sleep, interval)
    except SourceUnavailable:
        return wait_until(partial(read_status, backup), deadline, clock, sleep, interval)
