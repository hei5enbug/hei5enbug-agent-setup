from dataclasses import dataclass, replace
from threading import Lock


@dataclass(frozen=True)
class Job:
    key: str
    label: str
    state: str = "queued"
    note: str = ""


class Board:
    def __init__(self):
        self.gate = Lock()
        self.jobs = {}

    def add(self, key, label):
        with self.gate:
            self.jobs[key] = Job(key, label)

    def mark(self, key, state, note=""):
        with self.gate:
            self.jobs[key] = replace(self.jobs[key], state=state, note=note)

    def read(self, key):
        with self.gate:
            return self.jobs[key]
