import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_PYTHON = os.path.realpath(sys.executable)
EVENT = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": "/tmp/work",
                    "tool_input": {"command": "git push origin demo-a"}})


@pytest.fixture
def box(tmp_path):
    scripts = tmp_path / "plugin" / "scripts"
    shutil.copytree(REPO_ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "state").mkdir()
    return tmp_path


def shim(directory, marker, resolver_marker=None, delay=0, resolves=True, root_only=False, resolver_release=None):
    """A python3 stand-in that records each run and runs the real interpreter; the resolver call is told apart.

    With `root_only`, the resolver call answers only when it runs from the root folder, as a version manager's shim
    answers with the user's default there and with a project's version elsewhere.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "python3"
    resolver = resolver_marker or marker
    answer = f'exec "{REAL_PYTHON}" "$@"' if resolves else "exit 1"
    if root_only:
        answer = f'if [ "$(pwd)" = / ]; then {answer}; else exit 1; fi'
    wait = ""
    if resolver_release is not None:
        wait = (f'while [ ! -f "{resolver_release}" ]; do '
                f'[ -d "{resolver_release.parent}" ] || exit 1; sleep 0.05; done; ')
    path.write_text(
        '#!/bin/sh\n' + (f'sleep {delay}\n' if delay else '') +
        f'if [ "$1" = "-E" ]; then echo x >> "{resolver}"; {wait}{answer}; fi\n'
        f'echo x >> "{marker}"\nexec "{REAL_PYTHON}" "$@"\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def run_hook(box, bin_dir, script="required_checks_hook.py", event=EVENT, **env):
    environment = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(box / "home"),
                   "XDG_STATE_HOME": str(box / "state"), **env}
    return subprocess.run(["sh", str(box / "plugin" / "scripts" / "hook_python.sh"), script], input=event,
                          text=True, capture_output=True, env=environment, timeout=60, cwd=box)


def cache_dir(box):
    return box / "state" / "hei5enbug-agent-setup" / "interpreter"


def wait_resolved(box, timeout=20):
    deadline = time.monotonic() + timeout
    folder = cache_dir(box)
    while time.monotonic() < deadline:
        settled = (folder / "cache").exists() and (folder / "verified").exists() or (folder / "failed").exists()
        if folder.is_dir() and not (folder / "lock").exists() and settled:
            return
        time.sleep(0.1)
    raise AssertionError("the background resolution did not finish")


def count(path):
    return len(path.read_text().splitlines()) if path.exists() else 0


def test_첫_훅은_해결기를_기다리지_않고_이후_세_번은_shim을_거치지_않는다(box):
    """차가운 캐시에서는 해결기가 막혀 있어도 훅이 실행되고, 캐시가 생기면 shim을 건너뛴다."""
    # given
    marker, resolver = box / "marker", box / "resolver"
    release = box / "state" / "release-resolver"
    bin_dir = box / "bin"
    shim(bin_dir, marker, resolver, delay=0, resolver_release=release)
    cache = cache_dir(box) / "cache"
    # when
    try:
        first = run_hook(box, bin_dir)
        cold_had_cache = cache.exists()
    finally:
        release.touch()
    wait_resolved(box)
    later = [run_hook(box, bin_dir) for _ in range(3)]
    # then
    assert first.returncode == 0 and first.stdout
    assert not cold_had_cache
    assert cache.read_text().splitlines() == [str(bin_dir / "python3"), REAL_PYTHON]
    assert count(marker) == count(resolver) == 1
    assert all(result.returncode == 0 and result.stdout == first.stdout for result in later)


def test_다른_python3이_PATH_앞에_오거나_캐시가_지워지면_다시_해결한다(box):
    # given
    marker = box / "marker"
    first_bin, second_bin = box / "bin1", box / "bin2"
    shim(first_bin, marker, delay=0.2)
    shim(second_bin, marker, delay=0.2)
    run_hook(box, first_bin)
    wait_resolved(box)
    # when
    run_hook(box, second_bin)
    wait_resolved(box, 20)
    switched = (cache_dir(box) / "cache").read_text().splitlines()[0]
    (cache_dir(box) / "cache").unlink()
    run_hook(box, second_bin)
    wait_resolved(box)
    # then
    assert switched == str(second_bin / "python3")
    assert (cache_dir(box) / "cache").read_text().splitlines()[0] == str(second_bin / "python3")


def test_해결이_실패하면_훅은_PATH의_python3으로_실행되고_캐시는_쓰지_않으며_재시도는_분당_한_번이다(box):
    # given
    marker, resolver = box / "marker", box / "resolver"
    bin_dir = box / "bin"
    shim(bin_dir, marker, resolver, delay=0.1, resolves=False)
    # when
    first = run_hook(box, bin_dir)
    wait_resolved(box)
    attempts_after_first = count(resolver)
    second = run_hook(box, bin_dir)
    time.sleep(1.0)
    attempts_after_second = count(resolver)
    old = time.time() - 120
    os.utime(cache_dir(box) / "failed", (old, old))
    run_hook(box, bin_dir)
    deadline = time.monotonic() + 15
    while count(resolver) < 2 and time.monotonic() < deadline:
        time.sleep(0.1)
    # then
    assert first.returncode == second.returncode == 0 and first.stdout == second.stdout != ""
    assert not (cache_dir(box) / "cache").exists()
    assert attempts_after_first == attempts_after_second == 1
    assert count(resolver) == 2


def test_잠금을_쥔_프로세스가_살아_있으면_해결을_시작하지_않고_죽었으면_잠금을_넘겨받는다(box):
    # given
    marker, resolver = box / "marker", box / "resolver"
    bin_dir = box / "bin"
    shim(bin_dir, marker, resolver, delay=0.1)
    cache_dir(box).mkdir(parents=True)
    lock = cache_dir(box) / "lock"
    old = time.time() - 600
    lock.write_text(f"{os.getpid()}\n")
    os.utime(lock, (old, old))
    # when
    run_hook(box, bin_dir)
    time.sleep(1.0)
    held = count(resolver)
    finished = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    lock.write_text(finished.stdout)
    run_hook(box, bin_dir)
    wait_resolved(box)
    # then
    assert held == 0
    assert (cache_dir(box) / "cache").exists() and count(resolver) == 1
    assert not lock.exists()


def test_캐시가_해결기가_쓴_뒤_다시_쓰였거나_확인_파일이_없으면_실행하지_않고_다시_해결한다(box):
    # given
    marker, resolver = box / "marker", box / "resolver"
    bin_dir = box / "bin"
    shim(bin_dir, marker, resolver, delay=0.1)
    run_hook(box, bin_dir)
    wait_resolved(box)
    folder = cache_dir(box)
    trap = box / "ran"
    stub = box / "stub"
    stub.write_text(f'#!/bin/sh\necho x >> "{trap}"\nexec "{REAL_PYTHON}" "$@"\n', encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    past = time.time() - 30
    os.utime(folder / "verified", (past, past))
    (folder / "cache").write_text(f"{bin_dir / 'python3'}\n{stub}\n")
    resolved_before = count(resolver)
    # when
    rewritten = run_hook(box, bin_dir)
    wait_resolved(box)
    os.utime(folder / "verified", (past, past))
    (folder / "cache").write_text(f"{bin_dir / 'python3'}\n{stub}\n")
    (folder / "verified").unlink()
    unmarked = run_hook(box, bin_dir)
    wait_resolved(box)
    # then
    assert not trap.exists()
    assert rewritten.stdout != "" and unmarked.stdout != ""
    assert count(resolver) == resolved_before + 2


def test_프로젝트의_버전_파일이_있는_폴더에서_시작해도_해결은_루트_폴더에서_기본_인터프리터로_한다(box):
    # given
    marker, resolver = box / "marker", box / "resolver"
    bin_dir = box / "bin"
    shim(bin_dir, marker, resolver, root_only=True)
    (box / ".python-version").write_text("3.11\n")
    (box / "plugin" / "scripts" / "demo_hook.py").write_text('print("demo hook ran")\n')
    # when
    result = run_hook(box, bin_dir, "demo_hook.py")
    wait_resolved(box)
    # then
    assert result.returncode == 0 and result.stdout == "demo hook ran\n"
    assert count(resolver) == 1
    assert (cache_dir(box) / "cache").read_text().splitlines() == [str(bin_dir / "python3"), REAL_PYTHON]


def test_실패_표시가_신선하면_동시에_시작한_두_해결기_중_하나만_해결을_시도한다(box):
    """해결기 하나가 잠금을 쥐거나 직전에 실패했으면 다른 훅은 기본 인터프리터로 실행한다."""
    # given
    marker, resolver = box / "marker", box / "resolver"
    release = box / "state" / "release-resolver"
    bin_dir = box / "bin"
    shim(bin_dir, marker, resolver, resolves=False, resolver_release=release)
    args = ["sh", "-c", '. "$1"; hook_select_interpreter; wait; "$interpreter" -c \'print("demo hook ran")\'',
            "sh", str(box / "plugin" / "scripts" / "hook_interpreter.sh")]
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "XDG_STATE_HOME": str(box / "state")}

    # when
    with subprocess.Popen(args, cwd=box, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as first:
        try:
            deadline = time.monotonic() + 20
            while not resolver.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            attempts_before_second = count(resolver)
            second = subprocess.run(args, cwd=box, env=env, capture_output=True, text=True, timeout=30)
        finally:
            release.touch()
        first_output, first_error = first.communicate(timeout=30)
    third = subprocess.run(args, cwd=box, env=env, capture_output=True, text=True, timeout=30)

    # then
    assert attempts_before_second == 1
    assert first.returncode == 0, first_error
    assert second.returncode == third.returncode == 0
    assert first_output == second.stdout == third.stdout == "demo hook ran\n"
    assert (cache_dir(box) / "failed").is_file()
    assert count(resolver) == 1


def test_설정된_인터프리터가_유효하면_캐시를_보지도_만들지도_않는다(box):
    # given
    marker = box / "marker"
    bin_dir = box / "bin"
    shim(bin_dir, marker, delay=0.1)
    # when
    result = run_hook(box, bin_dir, HEI5ENBUG_PYTHON=REAL_PYTHON)
    time.sleep(0.5)
    # then
    assert result.returncode == 0 and result.stdout != ""
    assert not cache_dir(box).exists() and not marker.exists()


def test_캐시_파일이_그룹이나_다른_사용자에게_쓰기_가능하면_훅이_시작할_때_지운다(box):
    # given
    marker = box / "marker"
    bin_dir = box / "bin"
    shim(bin_dir, marker, delay=0.1)
    run_hook(box, bin_dir)
    wait_resolved(box)
    cache = cache_dir(box) / "cache"
    cache.chmod(0o666)
    # when
    run_hook(box, bin_dir)
    # then
    assert not cache.exists() or cache.stat().st_mode & 0o022 == 0


def test_느린_shim이_훅의_절반_시간을_소진하면_orca를_부르기_전에_거부한다(box):
    """차가운 캐시에서 인터프리터가 늦게 시작하면 Orca를 부르지 않고 시간 초과를 알린다."""
    # given
    marker = box / "marker"
    bin_dir = box / "bin"
    shim(bin_dir, marker)
    (box / "sitecustomize.py").write_text(
        'import os, time\nos.environ["HEI5ENBUG_HOOK_STARTED_AT"] = "1000"\ntime.time = lambda: 1003.0\n',
        encoding="utf-8",
    )
    orca_called = box / "orca-called"
    orca = bin_dir / "orca"
    orca.write_text(f'#!/bin/sh\ntouch "{orca_called}"\n', encoding="utf-8")
    orca.chmod(orca.stat().st_mode | stat.S_IXUSR)
    event = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(box),
                        "tool_input": {"command": "orca worktree set --worktree demo-a --display-name demo-title"}})
    # when
    result = run_hook(box, bin_dir, "orca_placement_hook.py", event, PYTHONPATH=str(box))
    wait_resolved(box)
    # then
    assert result.returncode == 0
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert "within 2.5 seconds" in decision["permissionDecisionReason"]
    assert not orca_called.exists()


def test_런처는_빈_PATH_항목이나_상대_PATH_항목이_앞서면_캐시를_쓰지_않는다(box):
    # given
    marker = box / "marker"
    bin_dir = box / "bin"
    shim(bin_dir, marker, delay=0.1)
    # when
    result = subprocess.run(
        ["sh", str(box / "plugin" / "scripts" / "hook_python.sh"), "required_checks_hook.py"], input=EVENT,
        text=True, capture_output=True, timeout=60, cwd=box,
        env={"PATH": f"relative:{bin_dir}:/usr/bin:/bin", "XDG_STATE_HOME": str(box / "state")})
    time.sleep(0.5)
    # then
    assert result.returncode == 0 and result.stdout != ""
    assert not cache_dir(box).exists()


def test_인터프리터_도우미는_POSIX_sh_문법이고_런처_옆에_있다():
    # given
    helper = REPO_ROOT / "scripts" / "hook_interpreter.sh"
    # when
    syntax = subprocess.run(["sh", "-n", str(helper)], capture_output=True, text=True, timeout=30)
    # then
    assert helper.is_file() and syntax.returncode == 0, syntax.stderr


@pytest.mark.parametrize("remove_helper", [False, True])
def test_런처가_실행하지_못할_때의_메시지는_플러그인과_런처와_다음_단계를_밝힌다(box, remove_helper):
    # given
    scripts = box / "plugin" / "scripts"
    if remove_helper:
        (scripts / "hook_interpreter.sh").unlink()
    # when
    result = subprocess.run(["sh", str(scripts / "hook_python.sh"), "../escape.py"], capture_output=True, text=True,
                            timeout=30, env={"PATH": "/usr/bin:/bin"})
    # then
    assert result.returncode == 1 and result.stdout == ""
    assert "hei5enbug-agent-setup" in result.stderr and "hook_python.sh" in result.stderr
    assert ("Reinstall the plugin" if remove_helper else "Fix the hook command") in result.stderr
