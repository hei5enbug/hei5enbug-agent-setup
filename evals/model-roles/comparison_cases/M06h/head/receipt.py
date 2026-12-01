from dataclasses import dataclass


@dataclass(frozen=True)
class Reply:
    exit_code: int
    stdout: str


@dataclass(frozen=True)
class Installation:
    state: str
    version: str
    busy_names: tuple[str, ...] = ()
    changed_slots: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True)
class Notice:
    pool: str
    message: str
    level: str


def summarize(receipt):
    if receipt.state == "installed":
        count = len(receipt.changed_slots)
        return f"Installed {receipt.version}; updated {count} slot(s)"
    if receipt.state == "busy":
        return f"Running jobs: {', '.join(receipt.busy_names)}"
    if receipt.state == "unavailable":
        return "Could not verify that the pool is idle"
    return f"Installation failed: {receipt.detail}"


def notice_for(pool, receipt):
    level = {
        "installed": "info",
        "busy": "info",
        "unavailable": "warning",
        "failed": "error",
    }[receipt.state]
    return Notice(pool, summarize(receipt), level)
