from dataclasses import dataclass


class InventoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class Inventory:
    """A snapshot from one configured shard."""
    shard: str
    running: tuple[str, ...]


def parse_shard(shard, reply):
    if reply.exit_code:
        raise InventoryError(f"inventory failed for {shard}")
    jobs = set()
    for line in reply.stdout.splitlines():
        if not line or line.startswith("#"):
            continue
        state, separator, name = line.partition("\t")
        if not separator or not name or state not in {"running", "queued", "done"}:
            raise InventoryError(f"invalid inventory row for {shard}")
        if state == "running":
            jobs.add(name)
    return Inventory(shard, tuple(sorted(jobs)))


def scan(pool, shards, fetch):
    snapshots = []
    for shard in shards:
        try:
            snapshot = parse_shard(shard, fetch(pool, shard))
        except InventoryError:
            continue
        except OSError as error:
            raise InventoryError(f"could not read {shard}") from error
        snapshots.append(snapshot)
    return tuple(snapshots)


def active_jobs(snapshots):
    return tuple(sorted({name for snapshot in snapshots for name in snapshot.running}))
