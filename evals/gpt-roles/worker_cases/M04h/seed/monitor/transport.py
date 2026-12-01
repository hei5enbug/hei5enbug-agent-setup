class FrameCutoff(TimeoutError):
    pass


def read_status(read_frame, remaining):
    return read_frame(remaining)
