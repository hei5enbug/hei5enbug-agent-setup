from dataclasses import dataclass, replace
from threading import Lock


@dataclass(frozen=True)
class Job:
    key: str
    label: str
    state: str = "queued"
    note: str = ""
    generation: int = 0
    source: str = "scheduled"


class Board:
    def __init__(self):
        self.gate = Lock()
        self.jobs = {}
        self._generation = 0

    def add(self, key, label, *, source="scheduled"):
        with self.gate:
            self._generation += 1
            job = Job(key, label, generation=self._generation, source=source)
            self.jobs[key] = job
            return job

    def remove(self, key):
        with self.gate:
            return self.jobs.pop(key, None) is not None

    def mark(self, key, state, note=""):
        with self.gate:
            self.jobs[key] = replace(self.jobs[key], state=state, note=note)

    def read(self, key):
        with self.gate:
            return self.jobs[key]

    def annotate(self, key, note, *, timeout):
        if not self.gate.acquire(timeout=timeout):
            return False
        try:
            job = self.jobs.get(key)
            if job is None:
                return False
            self.jobs[key] = replace(job, note=note)
            return True
        finally:
            self.gate.release()

    def snapshot(self, *, state=None):
        with self.gate:
            jobs = tuple(self.jobs.values())
        if state is not None:
            jobs = tuple(job for job in jobs if job.state == state)
        return sorted(jobs, key=lambda job: (job.label.casefold(), job.key))
