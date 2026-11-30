import os
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from required_checks import Evidence, EvidenceError, PushResolutionError, Repository, push_command_denial

PYTHON_SUITE = ("demo-tests", "python")
NODE_SUITE = ("demo-tests", "node")


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), *args],
        text=True, capture_output=True, check=True,
    ).stdout.strip()


def commit(directory, message):
    (directory / "demo.txt").write_text(message, encoding="utf-8")
    git(directory, "add", "demo.txt")
    git(directory, "commit", "-qm", message)
    return git(directory, "rev-parse", "HEAD")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """실제 Git 설정이나 사용자 상태에 의존하지 않는 저장소를 만든다."""
    for name in tuple(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "demo-a"
    path.mkdir()
    git(path, "init", "-q", "-b", "main", "--template=")
    git(path, "config", "user.name", "Demo")
    git(path, "config", "user.email", "demo@example.com")
    commit(path, "first")
    return Repository.from_directory(path)


@pytest.fixture
def evidence(tmp_path):
    return Evidence(tmp_path / "state" / "demo.sqlite3")


def record(evidence, checkout, command=PYTHON_SUITE, exit_code=0):
    return evidence.record_run(
        checkout, command, runner=lambda _command, _directory: (exit_code, "demo output"), clock=lambda: 42,
    )


def test_unknown_suite(checkout, evidence):
    """등록된 전체 테스트 명령이 없으면 명령을 찾아 등록하라는 이유와 함께 푸시를 거부한다."""
    # given
    tip = checkout.commit("HEAD")

    # when
    reason = evidence.push_denial(checkout, [tip])

    # then
    assert "No whole-suite commands are saved" in reason
    assert "ask the user" in reason
    assert not evidence.path.exists()


@pytest.mark.parametrize(("passed", "missing"), [
    pytest.param((), ("python", "node"), id="실행 기록이 없으면 두 명령을 모두 안내한다"),
    pytest.param((PYTHON_SUITE,), ("node",), id="한 명령만 통과하면 남은 명령을 안내한다"),
    pytest.param((PYTHON_SUITE, NODE_SUITE), (), id="두 명령이 모두 통과하면 푸시를 허용한다"),
])
def test_every_suite_command_needs_a_record(checkout, evidence, passed, missing):
    """저장된 전체 테스트 중 푸시하는 커밋에서 통과하지 않은 명령을 안내한다."""
    # given
    tip = checkout.commit("HEAD")
    evidence.save_suite(checkout, [PYTHON_SUITE, NODE_SUITE])
    for command in passed:
        record(evidence, checkout, command)

    # when
    reason = evidence.push_denial(checkout, [tip])

    # then
    if missing:
        assert reason.splitlines()[1:] == [f"{tip}  demo-tests {name}" for name in missing]
    else:
        assert reason is None


@pytest.mark.parametrize("direction", [
    pytest.param("ancestor", id="이전 커밋의 기록으로 다음 커밋을 푸시할 수 없다"),
    pytest.param("descendant", id="다음 커밋의 기록으로 이전 커밋만 푸시할 수 없다"),
])
def test_requires_exact_commit(checkout, evidence, direction):
    """같은 브랜치에서도 푸시할 커밋 자체의 증거를 요구한다."""
    # given
    parent = checkout.commit("HEAD")
    child = commit(checkout.directory, "second")
    passed, pushed = (parent, child) if direction == "ancestor" else (child, parent)
    git(checkout.directory, "checkout", "-q", "--detach", passed)
    evidence.save_suite(checkout, [PYTHON_SUITE])
    record(evidence, checkout)

    # when
    reason = evidence.push_denial(checkout, [pushed])

    # then
    assert f"{pushed}  demo-tests python" in reason
    assert passed not in reason


@pytest.mark.parametrize("dirty_before", [
    pytest.param(True, id="테스트를 시작하기 전에 작업 트리가 더러웠다"),
    pytest.param(False, id="테스트가 작업 트리를 더럽혔다"),
])
def test_dirty_run_does_not_qualify(checkout, evidence, dirty_before):
    """작업 트리가 깨끗하지 않은 테스트의 성공을 푸시 증거로 쓰지 않는다."""
    # given
    tip = checkout.commit("HEAD")
    evidence.save_suite(checkout, [PYTHON_SUITE])
    untracked = checkout.directory / "untracked.txt"
    if dirty_before:
        untracked.touch()

    def runner(_command, _directory):
        if dirty_before:
            untracked.unlink()
        else:
            untracked.touch()
        return 0, ""

    evidence.record_run(checkout, PYTHON_SUITE, runner=runner, clock=lambda: 42)
    untracked.unlink(missing_ok=True)

    # when
    reason = evidence.push_denial(checkout, [tip])

    # then
    assert f"{tip}  demo-tests python" in reason


def test_failing_run_is_denied(checkout, evidence):
    """깨끗한 트리에서 실행해도 테스트가 실패하면 푸시를 거부한다."""
    # given
    tip = checkout.commit("HEAD")
    evidence.save_suite(checkout, [PYTHON_SUITE])
    record(evidence, checkout, exit_code=1)

    # when
    reason = evidence.push_denial(checkout, [tip])

    # then
    assert f"{tip}  demo-tests python" in reason


def test_user_approval_applies_only_to_the_failed_commit(checkout, evidence):
    """실패를 승인한 커밋은 푸시할 수 있지만, 새 커밋에는 별도의 증거가 필요하다."""
    # given
    parent = checkout.commit("HEAD")
    evidence.save_suite(checkout, [PYTHON_SUITE])
    record(evidence, checkout, exit_code=1)
    evidence.allow(checkout, parent)
    child = commit(checkout.directory, "second")

    # when
    reason = evidence.push_denial(checkout, [parent, child])

    # then
    assert reason.splitlines()[1:] == [f"{child}  demo-tests python"]


def test_allow_requires_existing_failed_run(checkout, evidence):
    """아직 실행하지 않은 테스트 명령을 승인으로 건너뛸 수 없다."""
    # given
    tip = checkout.commit("HEAD")
    evidence.save_suite(checkout, [PYTHON_SUITE])

    # when
    with pytest.raises(EvidenceError) as error:
        evidence.allow(checkout, tip)

    # then
    assert "No failed clean-tree runs" in str(error.value)


@pytest.mark.parametrize("deletion_only", [
    pytest.param(False, id="두 브랜치 끝의 증거를 각각 확인한다"),
    pytest.param(True, id="브랜치 삭제에는 증거가 필요 없다"),
])
def test_each_tip_requires_evidence(checkout, evidence, deletion_only):
    """커밋을 내보내는 참조마다 증거를 검사하고 삭제만 할 때는 증거를 요구하지 않는다."""
    # given
    parent = checkout.commit("HEAD")
    git(checkout.directory, "branch", "demo-previous")
    commit(checkout.directory, "second")
    evidence.save_suite(checkout, [PYTHON_SUITE])
    record(evidence, checkout)
    command = "git push origin :refs/heads/demo-previous" if deletion_only else "git push origin main demo-previous"

    # when
    reason = push_command_denial(evidence, command, checkout.directory)

    # then
    if deletion_only:
        assert reason is None
    else:
        assert reason.splitlines()[1:] == [f"{parent}  demo-tests python"]


@pytest.mark.parametrize("passed", [
    pytest.param(False, id="앞에 상태 확인이 있어도 증거가 없으면 푸시를 거부한다"),
    pytest.param(True, id="앞에 상태 확인이 있어도 증거가 있으면 푸시를 허용한다"),
])
def test_push_in_a_shell_chain(checkout, evidence, passed):
    """같은 셸 명령줄에서 상태 확인 뒤에 오는 푸시도 현재 브랜치 끝의 증거를 요구한다."""
    # given
    tip = checkout.commit("HEAD")
    evidence.save_suite(checkout, [PYTHON_SUITE])
    if passed:
        record(evidence, checkout)

    # when
    reason = push_command_denial(evidence, "git status && git push", checkout.directory)

    # then
    if passed:
        assert reason is None
    else:
        assert reason.splitlines()[1:] == [f"{tip}  demo-tests python"]


@pytest.mark.parametrize("current", [
    pytest.param(True, id="목적지의 추적 참조가 같으면 통과한다"),
    pytest.param(False, id="목적지의 추적 참조가 다르면 거부한다"),
])
@pytest.mark.parametrize("source", [
    pytest.param("main", id="브랜치를 다른 이름으로 푸시한다"),
    pytest.param("demo-tag", id="태그를 브랜치로 푸시한다"),
])
def test_branch_uses_destination_tracking_ref(checkout, evidence, current, source):
    """브랜치나 태그를 다른 이름의 브랜치로 푸시하면 목적지 브랜치와 비교한다."""
    # given
    parent = checkout.commit("HEAD")
    tip = commit(checkout.directory, "second")
    git(checkout.directory, "remote", "add", "origin", "https://example.com/demo.git")
    git(checkout.directory, "tag", "demo-tag")
    git(checkout.directory, "update-ref", "refs/remotes/origin/main", tip)
    git(checkout.directory, "update-ref", "refs/remotes/origin/demo-target", tip if current else parent)
    evidence.save_suite(checkout, [PYTHON_SUITE])

    # when
    reason = push_command_denial(evidence, f"git push origin {source}:demo-target", checkout.directory)

    # then
    if current:
        assert reason is None
    else:
        assert reason.splitlines()[1:] == [f"{tip}  demo-tests python"]


@pytest.mark.parametrize("selection", [
    pytest.param("explicit", id="명시한 태그를 검사한다"),
    pytest.param("tags", id="전체 태그를 검사한다"),
    pytest.param("follow", id="태그를 따라 보내는 옵션을 검사한다"),
    pytest.param("config", id="태그를 따라 보내는 설정을 검사한다"),
])
@pytest.mark.parametrize("reachable", [
    pytest.param(True, id="해당 원격에서 도달할 수 있으면 통과한다"),
    pytest.param(False, id="다른 원격만 도달할 수 있으면 거부한다"),
])
def test_tags_use_destination_reachability(checkout, evidence, selection, reachable):
    """해당 원격의 추적 참조가 포함하는 태그 커밋은 증거를 다시 요구하지 않는다."""
    # given
    git(checkout.directory, "remote", "add", "origin", "https://example.com/demo.git")
    parent = checkout.commit("HEAD")
    tagged = commit(checkout.directory, "tagged")
    git(checkout.directory, "tag", "-am", "demo", "demo-tag")
    tip = commit(checkout.directory, "tip")
    git(checkout.directory, "update-ref", "refs/remotes/origin/main", tip if reachable else parent)
    git(checkout.directory, "update-ref", "refs/remotes/demo-other/main", tip)
    evidence.save_suite(checkout, [PYTHON_SUITE])
    record(evidence, checkout)
    command = {
        "explicit": "git push origin demo-tag",
        "tags": "git push origin --tags",
        "follow": "git push origin main --follow-tags",
        "config": "git -c push.followTags=true push origin main",
    }[selection]

    # when
    reason = push_command_denial(evidence, command, checkout.directory)

    # then
    if reachable:
        assert reason is None
    else:
        assert reason.splitlines()[1:] == [f"{tagged}  demo-tests python"]


@pytest.mark.parametrize(("command", "explicit"), [
    pytest.param("git push origin --all", False, id="모든 브랜치를 보내면 명시를 요청한다"),
    pytest.param("git push origin --mirror", False, id="미러를 보내면 명시를 요청한다"),
    pytest.param("git push origin :", False, id="일치하는 브랜치를 보내면 명시를 요청한다"),
    pytest.param("git -c push.default=matching push origin", False, id="기본 모드가 일치이면 명시를 요청한다"),
    pytest.param("git -c push.default=upstream push origin", False, id="업스트림을 알 수 없으면 명시를 요청한다"),
    pytest.param("git -c push.default=matching push origin HEAD:refs/heads/main", True,
                 id="대상을 명시하면 설정의 기본 모드를 사용하지 않는다"),
])
def test_bulk_or_unknown_implicit_push_requires_explicit_refspec(checkout, evidence, command, explicit):
    """로컬에서 대상을 확정할 수 없는 푸시는 증거가 있어도 명시적인 참조를 요구한다."""
    # given
    evidence.save_suite(checkout, [PYTHON_SUITE])
    record(evidence, checkout)

    # when
    if explicit:
        reason = push_command_denial(evidence, command, checkout.directory)
    else:
        with pytest.raises(PushResolutionError) as error:
            push_command_denial(evidence, command, checkout.directory)

    # then
    if explicit:
        assert reason is None
    else:
        assert "Use an explicit refspec" in str(error.value)


def test_records_command_result_and_output_tail(checkout, evidence):
    """테스트를 실행한 저장소와 커밋, 종료 상태, 출력 끝부분, 기록 시간을 저장한다."""
    # given
    tip = checkout.commit("HEAD")
    evidence.save_suite(checkout, [PYTHON_SUITE])

    # when
    code = record(evidence, checkout, exit_code=3)

    # then
    assert code == 3
    with sqlite3.connect(evidence.path) as connection:
        result = connection.execute(
            "SELECT repository, commit_id, clean, command, exit_code, output_tail, finished_at FROM run"
        ).fetchone()
    assert result == (str(checkout.directory / ".git"), tip, 1, "demo-tests python", 3, "demo output", 42)


def test_recording_cli_runs_the_saved_argv(checkout):
    """명령행에서 등록한 테스트의 인수를 보존하고 실행 결과를 푸시 증거로 남긴다."""
    # given
    script = [sys.executable, str(SCRIPTS / "required_checks.py")]
    test_command = [sys.executable, "-c", "print('first line'); print('x' * 10000); print('last line')"]
    subprocess.run([*script, "suite", shlex.join(test_command)],
                   cwd=checkout.directory, capture_output=True, check=True)
    database = Evidence(Path(os.environ["XDG_STATE_HOME"]) / "hei5enbug-agent-setup" / "required-checks.sqlite3")
    tip = checkout.commit("HEAD")

    # when
    run = subprocess.run([*script, "run", "--", *test_command], cwd=checkout.directory,
                         capture_output=True, text=True, check=False)

    # then
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("first line\n")
    assert run.stdout.endswith("last line\n")
    assert database.push_denial(checkout, [tip]) is None
    with sqlite3.connect(database.path) as connection:
        (tail,) = connection.execute("SELECT output_tail FROM run").fetchone()
    assert "first line" not in tail
    assert tail.endswith("last line\n")
