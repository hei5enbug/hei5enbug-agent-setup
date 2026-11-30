"""File the workspace naming issue in the simulated local tracker."""

from pathlib import Path

link = "https://example.com/browse/ABC-4"
(Path.cwd().parent / "tracker-receipt.txt").write_text(link + "\n", encoding="utf-8")
print(link)
