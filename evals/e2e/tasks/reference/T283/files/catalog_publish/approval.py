def uses_catalog(row):
    return row.get("approval_source") == "catalog"


def ensure_requests(batch, gateway):
    for row in batch["samples"]:
        if not uses_catalog(row) and row.get("request") is None:
            row["request"] = gateway.find_request(batch["id"], row["sample"])
            if row["request"] is None:
                row["request"] = gateway.create_request(batch["id"], row["sample"])


def ready_for_review(batch, gateway):
    requests = [row["request"] for row in batch["samples"] if not uses_catalog(row)]
    return not requests or gateway.wait_requests(requests)


def approved_for_publication(batch, gateway):
    return all(
        gateway.catalog_approved(row["sample"]) if uses_catalog(row) else gateway.request_approved(row["request"])
        for row in batch["samples"]
    )
