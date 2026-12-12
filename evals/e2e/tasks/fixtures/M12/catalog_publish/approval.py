def ensure_requests(batch, gateway):
    for row in batch["samples"]:
        if row.get("request") is None:
            row["request"] = gateway.find_request(batch["id"], row["sample"])
            if row["request"] is None:
                row["request"] = gateway.create_request(batch["id"], row["sample"])


def ready_for_review(batch, gateway):
    requests = [row["request"] for row in batch["samples"] if row.get("request")]
    return len(requests) == len(batch["samples"]) and gateway.wait_requests(requests)


def approved_for_publication(batch, gateway):
    return all(gateway.request_approved(row["request"]) for row in batch["samples"])
