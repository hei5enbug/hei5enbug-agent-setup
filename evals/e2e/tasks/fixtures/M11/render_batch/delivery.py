from .checkpoint import load, save


def _advance(path, state, client):
    ids = [job["id"] for job in state["jobs"]]
    waiting = [job_id for job_id in ids if job_id not in state["ready"]]
    if waiting:
        state["ready"].extend(client.wait(waiting, state["deferred_until"]))
    save(path, state)
    return {"complete": all(job_id in state["ready"] for job_id in ids),
            "ready": [job_id for job_id in ids if job_id in state["ready"]]}


def start_delivery(path, jobs, client):
    return _advance(path, {"jobs": jobs, "deferred_until": {}, "ready": []}, client)


def resume_delivery(path, client):
    return _advance(path, load(path), client)
