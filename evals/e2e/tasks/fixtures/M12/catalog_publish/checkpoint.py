import json


def load(path):
    """Read the last saved stage. Legacy rows may lack a request id.

    The approval service can already have a request for such a row if the
    process stopped before recording its receipt.
    """
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, batch):
    path.write_text(json.dumps(batch), encoding="utf-8")
