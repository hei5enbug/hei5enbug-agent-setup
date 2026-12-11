def lookup(job, gateway):
    if job.source != "restored":
        return None
    try:
        return gateway.find_confirmation(job.key, job.generation, timeout=2)
    except TimeoutError:
        return None
