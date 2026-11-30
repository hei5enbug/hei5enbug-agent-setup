from threading import Lock


class Refresh:
    def __init__(self):
        self._gate = Lock()
        self.states = {}

    def apply_one(self, job, send, wait_for_confirmation):
        with self._gate:
            self.states[job] = "sent"
            send(job)
        wait_for_confirmation(job)
        with self._gate:
            self.states[job] = "confirmed"

    def update_status(self, job, status, timeout):
        if not self._gate.acquire(timeout=timeout):
            raise TimeoutError(f"could not update {job}")
        try:
            self.states[job] = status
        finally:
            self._gate.release()
