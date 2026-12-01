from dataclasses import dataclass


@dataclass(frozen=True)
class SourceRule:
    check_existing: bool
    lookup_seconds: float
    confirm_seconds: float


DEFAULT = SourceRule(check_existing=False, lookup_seconds=0, confirm_seconds=5)
RESTORED = SourceRule(check_existing=True, lookup_seconds=2, confirm_seconds=5)
OPERATOR = SourceRule(check_existing=False, lookup_seconds=0, confirm_seconds=10)


def source_rules(source):
    if source == "restored":
        return RESTORED
    if source == "operator":
        return OPERATOR
    return DEFAULT
