from dataclasses import dataclass

from launch.dispatch import Job


@dataclass(frozen=True)
class Entry:
    job: Job
    attempt: int
    cancelled: bool = False


def run_due(dispatch, entry):
    if entry.cancelled:
        return False
    return dispatch.launch(entry.job, entry.attempt)
