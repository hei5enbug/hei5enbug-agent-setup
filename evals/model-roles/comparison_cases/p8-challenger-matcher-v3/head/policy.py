from dataclasses import dataclass

PROFILE_EXTRAS = {"compat": True, "exact": False}


@dataclass
class Rule:
    variant: str
    required: dict[str, str]
    allow_extra: bool = False


def load_rule(entry):
    profile = entry.get("profile", "compat")
    return Rule(entry["variant"], entry["required"], allow_extra=PROFILE_EXTRAS[profile])


def decision(rule, variant, options):
    required_match = rule.required.items() <= options.items()
    extras_match = rule.allow_extra or options.keys() == rule.required.keys()
    if variant == rule.variant and required_match and extras_match:
        return "auto-approved"
    return "manual review"
