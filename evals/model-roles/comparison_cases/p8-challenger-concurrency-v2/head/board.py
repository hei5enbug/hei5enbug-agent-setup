from contextlib import contextmanager
from dataclasses import dataclass, replace
from threading import Lock


@dataclass(frozen=True)
class Job:
    key: str
    label: str
    generation: int
    source: str = "scheduled"
    state: str = "queued"
    note: str = ""


class Board:
    def __init__(self):
        self.gate = Lock()
        self.jobs = {}

    def add(self, key, label, source="scheduled"):
        with self.gate:
            previous = self.jobs.get(key)
            generation = previous.generation + 1 if previous else 0
            job = Job(key, label, generation, source)
            self.jobs[key] = job
            return job

    def remove(self, key):
        with self.gate:
            self.jobs.pop(key, None)

    @contextmanager
    def view(self, key):
        with self.gate:
            yield self.jobs.get(key)

    def apply(self, request, state):
        with self.gate:
            current = self.jobs.get(request.key)
            if current is None or current.generation != request.generation:
                return False
            self.jobs[request.key] = replace(current, state=state)
            return True

    def annotate(self, key, note, timeout=0.05):
        if not self.gate.acquire(timeout=timeout):
            return False
        try:
            self.jobs[key] = replace(self.jobs[key], note=note)
            return True
        finally:
            self.gate.release()
