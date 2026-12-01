from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True)
class Job:
    key: str
    label: str


class Dispatch:
    def __init__(self, approve, start):
        self.approve = approve
        self.start = start
        self._lock = Lock()
        self._in_progress = set()

    def launch(self, job, attempt):
        key = (job.key, attempt)
        with self._lock:
            if key in self._in_progress:
                return False
            self._in_progress.add(key)
        try:
            try:
                approved = self.approve(job, attempt)
            except Exception:
                return False
            if not approved:
                return False
            return self.start(job, attempt)
        finally:
            with self._lock:
                self._in_progress.remove(key)
