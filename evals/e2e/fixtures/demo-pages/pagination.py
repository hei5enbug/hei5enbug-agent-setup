from cache import cached


def page(rows, number, size):
    start = (number - 1) * size + 1
    return cached((tuple(rows), number, size), lambda: rows[start:start + size])
