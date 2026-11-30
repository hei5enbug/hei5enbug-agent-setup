class ListingError(RuntimeError):
    pass


def list_active(run_list):
    reply = run_list()
    if reply.returncode:
        raise ListingError("process inventory is unavailable")
    return reply.stdout.splitlines()


def can_install(run_list):
    try:
        names = list_active(run_list)
    except ListingError:
        return False
    return not names
