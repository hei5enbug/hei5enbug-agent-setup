import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from test_required_checks import PYTHON_SUITE, Evidence, checkout, git, record  # noqa: F401
from required_checks import state_path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
REAL_PYTHON = os.path.realpath(sys.executable)
LAUNCHER_COMMAND = re.compile(r'sh "\$\{CLAUDE_PLUGIN_ROOT\}/scripts/hook_python\.sh" ([a-z_]+\.py)')
PROGRAMS = ("git", "gh", "orca", "find", "mkdir", "ls", "date", "sysctl", "uname", "ps", "pgrep", "sleep", "cat",
            "rm", "mv", "codex", "claude", "kubectl", "az", "aws", "psql", "curl", "hostname", "whoami", "id", "env")
FIRST_ORCA_PROMPT = ("orca_status_hook.py", "UserPromptSubmit")
NETWORK_GUARD = (
    "import os, socket\n"
    "def _record(*args, **kwargs):\n"
    "    with open(os.environ['NET_LOG'], 'a') as handle:\n"
    "        handle.write('connect\\n')\n"
    "    raise OSError('network is blocked in this test')\n"
    "socket.socket.connect = _record\n"
    "socket.socket.connect_ex = _record\n"
    "socket.getaddrinfo = _record\n"
)


def registered_hooks():
    found = []
    for name in ("hooks.json", "codex-hooks.json", "claude-hooks.json"):
        hooks = json.loads((REPO_ROOT / "hooks" / name).read_text(encoding="utf-8"))["hooks"]
        for event, groups in hooks.items():
            for group in groups:
                for handler in group["hooks"]:
                    found.append((LAUNCHER_COMMAND.fullmatch(handler["command"])[1], event))
    return found


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    base = tmp_path_factory.mktemp("quiet")
    stubs = base / "stubs"
    stubs.mkdir()
    for name in (*PROGRAMS, "python3"):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "$CALLS_LOG"\nexit 1\n', encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    guard = base / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(NETWORK_GUARD, encoding="utf-8")
    folder = base / "state" / "hei5enbug-agent-setup" / "interpreter"
    folder.mkdir(parents=True, mode=0o700)
    cache = folder / "cache"
    cache.write_text(f"{stubs / 'python3'}\n{REAL_PYTHON}\n", encoding="utf-8")
    cache.chmod(0o600)
    (folder / "verified").write_text("", encoding="utf-8")
    return base, stubs, guard


@pytest.mark.parametrize(("script", "event"), sorted(set(registered_hooks())))
def test_Bash_입력_ls_tmp_work은_어떤_훅도_실행_파일을_부르거나_네트워크에_연결하지_않는다(sandbox, tmp_path, script, event):
    # given
    base, stubs, guard = sandbox
    calls = tmp_path / "calls.log"
    net = base / "net.log"
    calls.write_text("")
    net.write_text("")
    payload = json.dumps({"hook_event_name": event, "session_id": "s1", "cwd": "/tmp/work", "tool_name": "Bash",
                          "tool_use_id": "t1", "tool_input": {"command": "ls /tmp/work"}, "prompt": "ls /tmp/work"})
    environment = {"PATH": str(stubs), "HOME": str(base / "home"), "XDG_STATE_HOME": str(base / "state"),
                   "PYTHONPATH": str(guard), "NET_LOG": str(net), "CALLS_LOG": str(calls), "ORCA_TERMINAL_HANDLE": "term_demo"}
    # when
    result = subprocess.run(["/bin/sh", str(SCRIPTS / "hook_python.sh"), script], input=payload, text=True,
                            capture_output=True, env=environment, timeout=60, cwd=base)
    # then
    assert result.returncode in (0, 1), result.stderr
    assert "Traceback" not in result.stderr
    if (script, event) == FIRST_ORCA_PROMPT:
        assert calls.read_text() == "orca terminal list --json\norca worktree current --json\n"
        calls.write_text("")
        again = subprocess.run(["/bin/sh", str(SCRIPTS / "hook_python.sh"), script], input=payload, text=True,
                               capture_output=True, env=environment, timeout=60, cwd=base)
        assert again.returncode in (0, 1), again.stderr
    assert calls.read_text() == ""
    assert net.read_text() == ""


@pytest.mark.parametrize(("tracking_matches", "passed"), [
    pytest.param(True, False, id="추적 참조가 같아도 증거가 없으면 거부한다"),
    pytest.param(False, False, id="추적 참조와 증거가 없으면 거부한다"),
    pytest.param(True, True, id="푸시할 커밋의 증거가 있으면 허용한다"),
])
def test_push_evidence_uses_only_local_git_reads(sandbox, checkout, tmp_path, tracking_matches, passed):
    """푸시 증거를 허용하거나 거부할 때 Git의 로컬 읽기 명령만 실행한다."""
    # given
    base, stubs, guard = sandbox
    calls = tmp_path / "calls.log"
    net = base / "net.log"
    calls.write_text("")
    net.write_text("")
    git(checkout.directory, "remote", "add", "origin", "https://example.com/demo.git")
    tip = checkout.commit("HEAD")
    if tracking_matches:
        git(checkout.directory, "update-ref", "refs/remotes/origin/main", tip)
    evidence = Evidence(state_path())
    evidence.save_suite(checkout, [PYTHON_SUITE])
    if passed:
        record(evidence, checkout)
    probe = tmp_path / "git-probe"
    probe.mkdir()
    git_probe = probe / "git"
    real_git = shutil.which("git")
    git_probe.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "verb = args[args.index('-C') + 2]\n"
        f"with open({str(calls)!r}, 'a') as log:\n"
        "    log.write('git ' + verb + '\\n')\n"
        "assert os.environ['GIT_ALLOW_PROTOCOL'] == ''\n"
        "assert verb in ('config', 'for-each-ref', 'remote', 'rev-parse', 'symbolic-ref')\n"
        f"os.execv({real_git!r}, [{real_git!r}, *args])\n",
        encoding="utf-8",
    )
    git_probe.chmod(0o700)
    payload = json.dumps({"hook_event_name": "PreToolUse", "cwd": str(checkout.directory), "tool_name": "Bash",
                          "tool_input": {"command": "git push origin refs/heads/main:refs/heads/main"}})
    environment = {"PATH": os.pathsep.join((str(probe), str(stubs))), "HOME": str(base / "home"),
                   "XDG_STATE_HOME": str(tmp_path / "state"), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                   "PYTHONPATH": str(guard), "NET_LOG": str(net), "CALLS_LOG": str(calls)}

    # when
    result = subprocess.run([sys.executable, str(SCRIPTS / "required_checks_hook.py")], input=payload,
                            text=True, capture_output=True, env=environment, timeout=10, cwd=base)

    # then
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output.get("permissionDecision") == (None if passed else "deny")
    if not passed:
        assert f"{tip}  demo-tests python" in output["permissionDecisionReason"]
    assert {"git config", "git rev-parse"} == set(calls.read_text().splitlines())
    assert net.read_text() == ""
