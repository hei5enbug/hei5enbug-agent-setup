from dataclasses import dataclass


@dataclass(frozen=True)
class Reply:
    exit_code: int
    stdout: str
