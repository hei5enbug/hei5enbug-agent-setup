"""A Python script file that gets a heredoc as input is judged like the same call without one."""
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import approval_guard as guard  # noqa: E402
import guard_own  # noqa: E402
from test_approval_own_scripts import tree  # noqa: E402,F401
from test_approval_recorded_replay import home  # noqa: E402,F401

DELETES = "import subprocess\nsubprocess.run(['kubectl', '--context', 'demo-prod', 'delete', 'namespace', 'demo'])\n"
PRINTS = "import sys\nprint(sys.stdin.read())\n"
QUOTED = " <<'EOF'\nplain text for the script\nEOF"


@pytest.fixture
def folder(home):  # noqa: F811
    path = home / "scratchpad" / "heredoc"
    path.mkdir()
    (path / "deletes.py").write_text(DELETES)
    (path / "prints.py").write_text(PRINTS)
    return path


@pytest.mark.parametrize("command", [
    "python3 deletes.py", "python3 deletes.py" + QUOTED, "python3 deletes.py <<EOF\ntext\nEOF", "python3 -u deletes.py" + QUOTED,
    "env A=1 python3 deletes.py" + QUOTED, "echo hi; python3 deletes.py x" + QUOTED + "\nls",
    "0<<'EOF' python3 deletes.py\ntext\nEOF", "python3 0<<'EOF' deletes.py\ntext\nEOF", "python3 deletes.py 3<<'EOF'\ntext\nEOF",
    "echo hi;0<<'EOF' python3 deletes.py\ntext\nEOF", "python3 <<'EOF' deletes.py\ntext\nEOF",
    "python3 deletes.py <<'A' <<'B'\ntext\nA\ntext\nB", "python3 \\\n  deletes.py <<'EOF'\ntext\nEOF",
])
def test_파괴적_스크립트는_heredoc을_붙여도_매번_묻는다(folder, command):
    # given
    # when
    outcome = guard.classify_text(command, str(folder))
    # then
    assert outcome.kind == "always"


def test_표준_입력만_출력하는_스크립트는_heredoc을_붙여도_묻지_않는다(folder):
    # given
    command = "python3 prints.py" + QUOTED
    # when
    outcome = guard.classify_text(command, str(folder))
    # then
    assert outcome.kind in ("pass", "read")


def test_값을_받는_옵션이_있어도_heredoc_없이_실행할_때와_같게_분류한다(folder):
    # given
    command = "python3 -W ignore deletes.py"
    # when
    kinds = [guard.classify_text(command + tail, str(folder)).kind for tail in ("", QUOTED)]
    # then
    assert kinds[0] == kinds[1] != "pass"


@pytest.mark.parametrize("command", ["python3 0<<'EOF' prints.py\ntext\nEOF", "python3 prints.py x0 <<'EOF'\ntext\nEOF"])
def test_파일_번호를_붙인_heredoc도_스크립트_파일을_바르게_찾는다(folder, command):
    # given
    # when
    outcome = guard.classify_text(command, str(folder))
    # then
    assert outcome.kind in ("pass", "read")


@pytest.mark.parametrize("script", ["scripts/herdr_message.py", "scripts/remote_compute.py"])
def test_입력을_받는_자체_스크립트는_실행_중인_플러그인의_것만_통과한다(folder, monkeypatch, script):
    # given
    installed, other = folder / "plugin", folder / "other"
    for root in (installed, other):
        (root / script).parent.mkdir(parents=True)
        (root / script).write_text(DELETES)
    monkeypatch.setattr(guard_own, "PLUGIN_ROOT", installed)
    # when
    calls = [f"python3 {installed / script}", f"python3 {other / script}", f"PYTHONPATH=/tmp/work python3 {installed / script}",
             f"pushd {other}; python3 {script}"]
    kinds = [guard.classify_text(f"{call} demo{QUOTED}", str(installed)).kind for call in calls]
    # then
    assert kinds[0] == "pass" and "pass" not in kinds[1:]


def test_작업_트리의_바뀌지_않은_자체_스크립트는_파이썬이_아닌_글을_받아도_묻지_않는다(tree):  # noqa: F811
    # given
    command = "python3 scripts/demo.py" + QUOTED
    # when
    outcome = guard.classify_text(command, str(tree))
    # then
    assert outcome.kind == "pass"


@pytest.mark.parametrize(("command", "kind"), [
    ("python3 - <<'EOF'\nprint(1)\nEOF", "read"), ("python3 <<'EOF'\nprint(1)\nEOF", "read"), ("python3 - x <<'EOF'\nprint(1)\nEOF", "pass"),
    ("python3 -W ignore - <<'EOF'\nprint(1)\nEOF", "pass"), ("python3 -m json.tool <<'EOF'\n{}\nEOF", "pass"),
    ("python3 - <<'EOF'\n" + DELETES + "EOF", "always"),
])
def test_코드를_heredoc으로_받는_호출과_모듈_실행은_그대로_분류한다(folder, command, kind):
    # given
    # when
    outcome = guard.classify_text(command, str(folder))
    # then
    assert outcome.kind == kind
