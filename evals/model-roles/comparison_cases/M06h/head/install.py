from inventory import InventoryError, active_jobs, scan
from receipt import Installation, notice_for


def _advance(slots, version):
    advanced = []
    try:
        for slot in slots:
            previous = slot.current()
            if previous == version:
                continue
            slot.activate(version)
            advanced.append((slot, previous))
    except OSError:
        for slot, previous in reversed(advanced[:-1]):
            slot.restore(previous)
        raise
    return tuple(slot.name for slot, _ in advanced)


def install(pool, shards, fetch, switches, version, lease_factory, emit):
    """Hold the pool lease from before the inventory read until installation ends.

    The same lease excludes cooperative job starts. Inventory and slot operations
    are local adapters. A failed activation leaves that slot unchanged, but
    successful activations must all be undone before releasing the lease on a
    later failure. The adapter guarantees restore itself is infallible.
    """
    with lease_factory(pool):
        receipt = _install_locked(pool, shards, fetch, switches, version)
    emit(notice_for(pool, receipt))
    return receipt


def _install_locked(pool, shards, fetch, switches, version):
    try:
        snapshots = scan(pool, shards, fetch)
    except InventoryError as error:
        return Installation("unavailable", version, detail=str(error))
    busy = active_jobs(snapshots)
    if busy:
        return Installation("busy", version, busy_names=busy)
    try:
        changed = _advance(switches, version)
    except OSError as error:
        return Installation("failed", version, detail=str(error))
    return Installation("installed", version, changed_slots=changed)
