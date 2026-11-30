from typing import NamedTuple


class Reply(NamedTuple):
    returncode: int
    stdout: str


def demo_inventory(state):
    return {
        "idle": Reply(0, ""),
        "busy": Reply(0, "demo-worker\n"),
        "unavailable": Reply(2, ""),
    }[state]
