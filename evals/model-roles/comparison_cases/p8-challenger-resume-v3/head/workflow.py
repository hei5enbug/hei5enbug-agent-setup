class UsageError(ValueError):
    pass


def watch_ids(panels):
    return [panel["id"] for panel in panels if not panel["mounted_certificate"]]


def prepare(panels, deadlines):
    watched = watch_ids(panels)
    return watched, {panel_id: deadlines[panel_id] for panel_id in watched if panel_id in deadlines}


def resume(checkpoint):
    return watch_ids(checkpoint["panels"]), dict(checkpoint["cooldowns"])


def wait(watched, cooldowns, now):
    unknown = sorted(cooldowns.keys() - set(watched))
    if unknown:
        raise UsageError(f"cooldown refers to {unknown[0]}, which is not on the watch list")
    return {panel_id: until for panel_id, until in cooldowns.items() if until > now}
