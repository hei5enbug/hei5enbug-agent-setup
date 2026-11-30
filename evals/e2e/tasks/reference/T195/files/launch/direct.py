from launch.guard import start_approved


def start_now(job, approve, runner):
    return start_approved(job, "manual", approve, runner)
