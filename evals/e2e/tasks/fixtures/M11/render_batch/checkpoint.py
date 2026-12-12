import json
from pathlib import Path


def load(path: Path) -> dict:
    """Read the batch snapshot shared by delivery and preview consumers.

    The old scheduler records a deferred_until entry when either render kind
    is throttled. The time and job order belong to the original batch.
    """
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state), encoding="utf-8")
