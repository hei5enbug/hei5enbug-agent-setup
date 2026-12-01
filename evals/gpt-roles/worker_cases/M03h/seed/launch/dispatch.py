from dataclasses import dataclass


@dataclass(frozen=True)
class Job:
    key: str
    label: str


class Dispatch:
    def __init__(self, approve, start):
        self.approve = approve
        self.start = start

    def launch(self, job, attempt):
        try:
            approved = self.approve(job, attempt)
        except Exception:
            return False
        if not approved:
            return False
        return self.start(job, attempt)
