"""Check the package and its tests for memo-prefixed identifier components."""

import io
import re
import sys
import tokenize
from pathlib import Path

root = Path(sys.argv[1])
found = []
for folder in ("tally", "tests"):
    for path in sorted((root / folder).rglob("*.py")):
        with tokenize.open(path) as source:
            for token in tokenize.generate_tokens(io.StringIO(source.read()).readline):
                if token.type == tokenize.NAME and re.search(r"(?:^|_)memo", token.string, re.IGNORECASE):
                    found.append(f"{path.relative_to(root)}:{token.start[0]}: {token.string}")
if found:
    print("use note, not memo, in names:\n" + "\n".join(found))
    sys.exit(1)
