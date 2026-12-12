class WaitClient:
    """Local wait service with the same input validation as the batch runner."""

    def __init__(self, ready_ids, now):
        self.ready_ids = set(ready_ids)
        self.now = now
        self.calls = []

    def wait(self, job_ids, deferred_until):
        self.calls.append((list(job_ids), dict(deferred_until)))
        if set(deferred_until).difference(job_ids):
            raise ValueError("deferral refers to a render outside this wait")
        if not job_ids:
            raise ValueError("a wait requires at least one render")
        return [
            job_id for job_id in job_ids
            if job_id in self.ready_ids and self.now >= deferred_until.get(job_id, self.now)
        ]
