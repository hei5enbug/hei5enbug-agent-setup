from launch.guard import start_approved


def resume_pending(pending, approve, runner):
    return start_approved(pending["job"], pending["attempt"], approve, runner)
