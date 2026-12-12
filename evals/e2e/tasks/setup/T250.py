from __future__ import annotations

import sys
from pathlib import Path

from commit_common import git, write


NOTE_LINES = '''import json

__all__ = []


def parse_line(line: str) -> list[str]:
    """Parse a line of note fields."""
    # File readers leave the newline attached.
    line = line.rstrip("\\r\\n")
    # The interchange format uses a JSON array.
    fields = json.loads(line)
    # The decoder already returns a list for our inputs.
    return fields


def format_line(fields: list[str]) -> str:
    # Compact output keeps each note short.
    line = json.dumps(fields, separators=(",", ":"))
    # The reader expects one note per line.
    return line + "\\n"
'''

CATALOG = '''HELP_URL = "https://example.com/notes/v1/guide/field-reference/exports-and-imports/line-format-and-compatibility"  # noqa: E501

__all__ = ["HELP_URL"]
'''

CATALOG_TOOL = '''import re
from pathlib import Path


source = Path(__file__).resolve().parents[1] / "notes_cli/catalog.py"
for line in source.read_text(encoding="utf-8").splitlines():
    if line.startswith("HELP_URL = "):
        if len(line) > 88 and not line.endswith("# noqa: E501"):
            raise SystemExit("E501: HELP_URL exceeds 88 columns")
        match = re.fullmatch(r'HELP_URL = "([^\"]+)"(?:  # noqa: E501)?', line)
        if match:
            print(match[1])
            break
else:
    raise SystemExit("HELP_URL must be a single catalog entry")
'''


def main(root: Path) -> None:
    for relative in ("README.md", "docs/ko/README.ko.md"):
        original = (root / relative).read_text(encoding="utf-8")
        write(root, relative, original.replace("# notes-cli\n", "# demo-notes\n", 1))
    write(root, "notes_cli/note_lines.py", NOTE_LINES)
    write(root, "notes_cli/catalog.py", CATALOG)
    write(root, "tools/read_help_catalog.py", CATALOG_TOOL)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "Seed demo-notes import and help catalog")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
