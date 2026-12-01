from monitor.status import ProbeInterrupted


class FrameCutoff(TimeoutError):
    pass


def read_status(read_frame, remaining):
    try:
        return read_frame(remaining)
    except FrameCutoff as error:
        raise ProbeInterrupted(str(error)) from error
