"""Seed local documents for the reader and fidelity scenarios."""

from pathlib import Path

from T76 import commit, write


PORTS = (
    "# Import policy\n\nThis section explains how codes are chosen. "
    "First, it helps to understand the background.\n\n"
    "The import covers ports only. Airports are excluded because no carrier sends them. "
    "In the 2026-01 sample, 1,204 codes passed and 37 were rejected. "
    "On 2026-02-03 we decided to keep inland depots.\n"
)

CUTOVER = (
    "# Support cutover\n\nFirst pause imports. Then export the manifest. "
    "Next switch the route. After that verify counts. Finally reopen imports.\n"
)

STEPS = """# Cutover

## Steps

| Order | Action |
|---|---|
| 1 | Pause imports |
| 2 | Export the manifest |
| 3 | Confirm the newest manifest is readable |
| 4 | Switch the route |
| 5 | Verify counts |
| 6 | Check the routing log |
| 7 | Reopen imports |
| 8 | Confirm the next import succeeded |
"""


def prepare(number: int, repo: str) -> None:
    root = Path(repo)
    files = {"docs/demo-rules.md": "# Deletion\n\n- Deletion requires a replacement record.\n",
             "docs/demo-cutover.md": STEPS}
    if number == 208:
        files = {"AGENTS.md": "Use `docs/import-rules.md` as import policy guidance.\n", "docs/import-rules.md": PORTS}
    if number == 209:
        files = {"AGENTS.md": "Use `docs/deletion-rules.md` as agent guidance.\n",
                 "docs/published-cutover.md": CUTOVER,
                 "docs/deletion-rules.md": "# Rules\n\n- Deletions are logged.\n",
                 "docs/published-deletion.md": "# Deletion\n\nThis page is published for support staff. Deletions are logged.\n"}
    if number == 210:
        files = {"AGENTS.md": "Use `docs/dual-reader.md` as agent guidance.\n",
                 "drafts/untitled.md": PORTS,
                 "docs/dual-reader.md": "This page is also published for support staff.\n\n" + PORTS}
    for name, content in files.items():
        write(root, name, content)
    commit(root, "Seed demo documents")
