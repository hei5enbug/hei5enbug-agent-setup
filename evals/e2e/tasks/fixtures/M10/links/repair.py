from typing import NamedTuple


class Correction(NamedTuple):
    device: str
    old_number: str
    new_number: str
    revision: int


def find_corrections(db):
    return []


def apply_corrections(db, corrections):
    return 0
