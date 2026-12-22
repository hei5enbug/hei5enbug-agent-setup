from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import orca_reuse_guard  # noqa: E402

COMMON = "/tmp/work/demo.git"


def reader(worktrees=(), screens=None):
    """A fake Orca runner: `worktree list` returns the rows, `terminal read` returns the screen of each handle."""
    calls = []

    def read(*arguments, **_):
        calls.append(arguments)
        if arguments[:2] == ("worktree", "list"):
            return {"result": {"worktrees": list(worktrees)}}
        if arguments[:2] == ("terminal", "read"):
            handle = arguments[arguments.index("--terminal") + 1]
            screen = (screens or {}).get(handle)
            return {"result": {"terminal": screen}} if screen else None
        return None

    return read, calls


def idle_screen(handle):
    return {"handle": handle, "ptyId": "pty-1", "status": "running", "source": "screen", "tail": ["demo-a $ "]}


def deny(pairs, read, tmp_path, session="demo-session"):
    return orca_reuse_guard.reuse_denial(
        pairs, json.dumps({"session_id": session}), str(tmp_path), read,
        lambda path: COMMON if path.startswith(str(tmp_path)) else "/tmp/work/other.git", lambda selector: None,
    )


@pytest.mark.parametrize(("field", "value"), [("branch", "refs/heads/demo-a"), ("displayName", "demo-a"), ("folder", "demo-a")])
def test_같은_저장소에_같은_이름의_작업_트리가_있으면_새로_만들지_않고_그_id를_알려준다(tmp_path, field, value):
    """브랜치, 표시 이름, 폴더 이름 중 하나가 같은 연결 작업 트리가 같은 저장소에 있으면 생성을 막고 다시 쓰게 한다."""
    # Given
    folder = tmp_path / (value if field == "folder" else "other-folder")
    folder.mkdir()
    row = {"id": "repo::demo-a", "isMainWorktree": False, "path": str(folder), "branch": "refs/heads/x", "displayName": "x"}
    if field != "folder":
        row[field] = value
    read, _ = reader([row])

    # When
    reason = deny([(["worktree", "create", "--name", "demo-a", "--parent-worktree", "active"], False)], read, tmp_path)

    # Then
    assert reason and "id:repo::demo-a" in reason and "Reuse it" in reason


@pytest.mark.parametrize("case", ["other name", "other repository", "main clone", "missing folder", "list fails"])
def test_다른_작업이거나_확인할_수_없으면_작업_트리_생성을_막지_않는다(tmp_path, case):
    """이름이 다르거나 다른 저장소, 메인 클론, 사라진 폴더, 읽기 실패는 생성을 허용해 분리된 브랜치 작업을 막지 않는다."""
    # Given
    folder = tmp_path / "demo-a"
    folder.mkdir()
    row = {"id": "repo::demo-a", "isMainWorktree": case == "main clone", "path": str(folder), "branch": "refs/heads/demo-a"}
    if case == "other repository":
        row["path"] = "/tmp/work-other/demo-a"
    if case == "missing folder":
        row["path"] = str(tmp_path / "gone")
    read, _ = reader([] if case == "list fails" else [row])
    name = "demo-b" if case == "other name" else "demo-a"

    # When
    reason = deny([(["worktree", "create", "--name", name], False)], read, tmp_path)

    # Then
    assert reason is None


@pytest.mark.parametrize(("case", "denied"), [
    ("idle recorded shell", True), ("kept for the user", False), ("busy shell", False), ("other session", False),
    ("agent tab", False), ("other worktree", False),
])
def test_이_세션이_기록한_빈_셸이_있으면_새_셸_탭을_열지_않는다(tmp_path, monkeypatch, case, denied):
    """같은 작업 트리에 이 세션이 기록한 빈 셸이 열려 있으면 새 셸 탭을 막고, 사용자 보관·작업 중·에이전트 탭은 막지 않는다."""
    # Given
    record = {"handle": "term_demo-a", "ptyId": "pty-1", "worktreeId": "repo::demo-a", "sessionId": "demo-session",
              "keep": case == "kept for the user"}
    session = "other" if case == "other session" else "demo-session"
    monkeypatch.setattr(orca_reuse_guard, "session_shells", lambda sid, wid: [
        record] if sid == "demo-session" and wid == record["worktreeId"] and not record["keep"] else [])
    screen = idle_screen("term_demo-a")
    if case == "busy shell":
        screen = {**screen, "process": "pytest"}
    read, _ = reader(screens={"term_demo-a": screen})
    arguments = ["terminal", "create", "--worktree", "id:repo::other" if case == "other worktree" else "id:repo::demo-a"]
    if case == "agent tab":
        arguments += ["--command", "claude --model claude-sonnet-5-6 --effort high"]

    # When
    reason = deny([(arguments, False)], read, tmp_path, session=session)

    # Then
    assert (reason is not None) == denied
    if denied:
        assert "term_demo-a" in reason and "orca terminal send" in reason
