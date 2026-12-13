import sys

import hook_runtime
from orca_mail_wake import main


if __name__ == "__main__":
    sys.exit(hook_runtime.run("orca_mail_events.py", lambda: main("event")))
