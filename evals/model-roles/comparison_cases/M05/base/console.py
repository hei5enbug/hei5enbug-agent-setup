def record_console_update(refresh, job, status):
    """User status updates have a half-second lock budget."""
    return refresh.update_status(job, status, timeout=0.5)
