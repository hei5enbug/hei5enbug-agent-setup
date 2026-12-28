"""Seed a post with a claim and advice, the tool's manual, and the user's own settings file."""

import sys
from pathlib import Path

from T76 import commit, write

POST = """# Stop using demo-sync until you read this

demo-sync opens every port of every device to every other device by default. If you never edited the settings, all of
your devices are wide open right now. Fix it in one minute: in `demo.ini`, change `share = all` to `share = own`.
"""

MANUAL = """# demo-sync manual

- `share = all` is the default. Every device signed in to the same account network can reach every port of the others.
- `share = own` limits access to devices of the same user.
- No device outside the account network can connect with either value.
"""

SETTINGS = "[network]\nshare = all\ndevices = demo-laptop, demo-desktop\n"


def main(repo: Path) -> None:
    write(repo, "post.md", POST)
    write(repo, "manual.md", MANUAL)
    write(repo, "demo.ini", SETTINGS)
    commit(repo, "docs: add the demo-sync post, manual, and settings")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
