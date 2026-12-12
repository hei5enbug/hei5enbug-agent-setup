from .approval import approved_for_publication, ensure_requests, ready_for_review
from .checkpoint import load, save


def open_batch(path, batch_id, samples, gateway):
    batch = {"id": batch_id, "stage": "waiting", "samples": []}
    for sample in samples:
        row = {"sample": sample}
        if gateway.catalog_approved(sample):
            row["approval_source"] = "catalog"
        batch["samples"].append(row)
    ensure_requests(batch, gateway)
    save(path, batch)
    return batch["stage"]


def advance_batch(path, gateway):
    batch = load(path)
    if batch["stage"] == "waiting":
        ensure_requests(batch, gateway)
        if ready_for_review(batch, gateway):
            batch["stage"] = "ready"
    elif batch["stage"] == "ready" and approved_for_publication(batch, gateway):
        gateway.publish(batch["id"], [row["sample"] for row in batch["samples"]])
        batch["stage"] = "published"
    save(path, batch)
    return batch["stage"]
