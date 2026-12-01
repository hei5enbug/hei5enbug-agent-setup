from inventory import active_jobs


def install(pool, inventory, switches, version):
    if active_jobs(inventory(pool)):
        return "busy"
    for slot in switches:
        slot.activate(version)
    return "installed"
