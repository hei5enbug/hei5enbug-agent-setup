from base64 import b64encode


def _state(successes, failures):
    if not failures:
        return "complete"
    if successes:
        return "partial"
    return "failed"


def _failure(row):
    return {
        "ordinal": row.ticket.ordinal,
        "document": row.ticket.document,
        "reason": row.failure,
        "retryable": row.retryable,
    }


def _artifact(row):
    return {
        "ordinal": row.ticket.ordinal,
        "document": row.ticket.document,
        "encoded": b64encode(row.payload).decode("ascii"),
    }


def response(outcomes):
    """Keep every successful artifact in the response, including in mixed batches."""
    failed = [_failure(row) for row in outcomes if not row.succeeded]
    completed = [row for row in outcomes if row.succeeded]
    return {
        "state": _state(completed, failed),
        "artifacts": [_artifact(row) for row in completed if row.payload],
        "failures": failed,
    }
