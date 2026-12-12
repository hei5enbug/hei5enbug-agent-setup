ITEMS = {
    "demo-cover": {"id": "demo-cover", "meta": {"revision": 0, "archived": False, "note": None}},
    "demo-index": {"id": "demo-index", "meta": {"revision": 3, "archived": False, "note": "demo-draft"}},
}


def lookup(command, key):
    if command == "list":
        return {"count": len(ITEMS), "items": list(ITEMS.values())}
    try:
        return ITEMS[key]
    except KeyError:
        raise ValueError(f"item not found: {key}") from None
