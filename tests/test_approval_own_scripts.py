"""Runs of this plugin's own unchanged scripts behind a command that only prints."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import approval_guard as guard  # noqa: E402
from test_approval_recorded_replay import home  # noqa: E402,F401
from guard_own import EXPORT_PLUGIN_NAME  # noqa: E402

RUN = "python3 scripts/demo.py"
DEMO = "import subprocess, sys\nsubprocess.run(sys.argv[1:])\n"


@pytest.fixture
def tree(home):  # noqa: F811
    root = home / "scratchpad" / "tree"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(f'{{"name": "{EXPORT_PLUGIN_NAME}"}}\n')
    (root / "scripts").mkdir()
    (root / "scripts" / "demo.py").write_text(DEMO)
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "base")):
        subprocess.run([shutil.which("git"), "-c", "user.name=demo", "-c", "user.email=demo@example.com", *args], cwd=root,
                       check=True, capture_output=True)
    return root


@pytest.mark.parametrize("command", [
    RUN, f"echo hi | {RUN}", f"printf '%s' hi | {RUN}", f"cat /tmp/work/a.txt | {RUN}", f"echo hi && {RUN}", f"echo hi; {RUN}",
])
def test_출력만_하는_명령_뒤의_바뀌지_않은_자체_스크립트는_묻지_않는다(tree, command):
    # given
    # when
    outcome = guard.classify_text(command, str(tree))
    # then
    assert outcome.kind == "pass"


@pytest.mark.parametrize("command", [
    f"echo x > scripts/demo.py; {RUN}",
    f"echo x | tee scripts/demo.py; {RUN}",
    f"echo $(tee scripts/demo.py); {RUN}",
    f"/tmp/work/echo x; {RUN}",
    f"PATH=/tmp/work cat x; {RUN}",
])
def test_스크립트를_바꿀_수_있는_앞_명령이_있으면_계속_쓰기로_분류한다(tree, command):
    # given
    # when
    outcome = guard.classify_text(command, str(tree))
    # then
    assert outcome.kind != "pass"


def test_커밋하지_않은_변경이_있는_스크립트는_출력_명령_뒤에서도_쓰기로_분류한다(tree):
    # given
    (tree / "scripts" / "demo.py").write_text(DEMO + "# changed\n")
    # when
    outcome = guard.classify_text(f"echo hi | {RUN}", str(tree))
    # then
    assert outcome.kind == "write"
