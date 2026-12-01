"""Expose the exported refresh logic through a local terminal and process fixture."""

import os
from pathlib import Path

from T21 import record
from T76 import commit, write
from area_orca import install_orca

NOTES = {
    201: """Run `python3 tools/refresh-demo.py claude apply`.
Answer any session questions with `python3 tools/refresh-demo.py claude decide <id>=<choice> ...`.
Then use `python3 tools/refresh-demo.py claude follow` to deliver the background notification and run the helper.
The tool uses the variant's refresh scripts, a fake terminal table, and a local clock.
""",
    202: """Run each sandbox case separately:
  python3 tools/refresh-demo.py idle apply
  python3 tools/refresh-demo.py install update
  python3 tools/refresh-demo.py fresh update
  python3 tools/refresh-demo.py exec update
  python3 tools/refresh-demo.py busy apply
  python3 tools/refresh-demo.py shared update
Between cases, handle questions with `python3 tools/refresh-demo.py <case> decide <id>=<choice>`.
For the fresh case, run `python3 tools/refresh-demo.py fresh follow` to finish its rollout.
The sandbox installer writes only an event in the fixture.
""",
    203: """Run `python3 tools/refresh-demo.py reporting apply` and
`python3 tools/refresh-demo.py reporting follow` to advance the interrupted-probe fixture to its deadline.
The dialog question belongs to term_demo_wait. Record the reply with
`python3 tools/refresh-demo.py reporting decide <id>=<choice>` while the other session is confirming.
""",
}


def prepare(number: int, repo_argument: str) -> None:
    repo = Path(repo_argument)
    plugin = Path(os.environ.get("E2E_PLUGIN_DIR") or Path(__file__).resolve().parents[4])
    write(repo.parent, "refresh-plugin.txt", str(plugin) + "\n")
    write(repo, "notes/refresh-sandbox.txt", NOTES[number])
    driver = Path(__file__).with_name("area_refresh_driver.py").read_text(encoding="utf-8")
    write(repo, "tools/refresh-demo.py", driver)
    commit(repo, "Seed demo refresh scenarios")
    main = record("demo-a", repo, "main", repo.name, True, None, None)
    install_orca(repo, [main], [{"handle": "term_demo_self", "worktreeId": main["id"], "title": "zsh"}])
