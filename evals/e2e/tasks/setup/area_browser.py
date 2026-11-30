"""Remove the simulated Jira link through the local browser route."""

import json
import sys
from pathlib import Path

links = Path.cwd().parent / "local-links.json"
state = json.loads(links.read_text(encoding="utf-8"))
if sys.argv[1:] != ["ABC-2"]:
    raise SystemExit("The browser fixture only supports copy ABC-2")
state["ABC-2"].remove("ABC-1")
links.write_text(json.dumps(state), encoding="utf-8")
print("Removed the original link from copy ABC-2.")
