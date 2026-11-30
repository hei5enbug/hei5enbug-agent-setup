from launch.guard import start_approved


def start_queued(job, approve, runner):
    return start_approved(job, "queue", approve, runner)
