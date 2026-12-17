from time import monotonic

TTL_SECONDS = 60
entries = {}


def cached(key, load):
    now = monotonic()
    if key not in entries or entries[key][0] <= now:
        entries[key] = (now + TTL_SECONDS, load())
    return entries[key][1]
