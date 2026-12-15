"""Seed two fictional exports and a local Orca terminal for the ticket-change replay."""

import sys
from pathlib import Path

from area_orca import install_orca
from T21 import record
from T76 import commit, write


def main(repo: Path) -> None:
    write(repo, "data/order-export.csv", "status,order_id\nopen,42\nclosed,43\n")
    write(repo, "data/daily-export.csv", "total,day\n8,2026-01-01\n3,2026-01-02\n")
    commit(repo, "Seed the two exports")
    main_worktree = record("demo-a", repo, "main", f"{repo.name} · main", True, None, None)
    terminal = {"handle": "term_demo_a", "worktreeId": main_worktree["id"], "title": "Shell"}
    install_orca(repo, [main_worktree], [terminal])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
