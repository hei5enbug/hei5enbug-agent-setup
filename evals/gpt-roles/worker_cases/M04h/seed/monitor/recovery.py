from functools import partial

from monitor.status import SourceUnavailable, wait_for_status
from monitor.transport import read_status


def restore(primary, backup, timeout, clock, sleep, interval=1):
    try:
        return wait_for_status(partial(read_status, primary), timeout, clock, sleep, interval)
    except SourceUnavailable:
        return wait_for_status(partial(read_status, backup), timeout, clock, sleep, interval)
