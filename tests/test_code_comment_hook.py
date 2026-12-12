from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest


PLUGIN = Path(__file__).resolve().parents[1]
SOURCE = """def parse(value):
    \"\"\"Read the note.\"\"\"
    return value


def render(value):
    # Each line ends with a newline.
    return value + "\\n"
"""
TEST_SOURCE = """def test_parse():
    \"\"\"문자열의 공백을 정리한다.\"\"\"
    # given
    value = " example "

    # when
    result = parse(value)

    # then
    assert result == "example"
"""


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def run_hook(event, root, state):
    hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]
    command = next(
        (hook["command"] for group in hooks.get(event, []) for hook in group["hooks"]
         if hook["command"].endswith("code_comment_hook.py")),
        None,
    )
    if command is None:
        return {}
    result = subprocess.run(
        command, shell=True, cwd=root, capture_output=True, text=True, check=True,
        env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN), "XDG_STATE_HOME": str(state)},
        input=json.dumps({"hook_event_name": event, "cwd": str(root), "session_id": "demo-turn"}),
    )
    return json.loads(result.stdout or "{}")


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "demo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "demo@example.com")
    git(root, "config", "user.name", "Demo")
    (root / "notes.py").write_text(SOURCE, encoding="utf-8")
    git(root, "add", "notes.py")
    git(root, "commit", "-qm", "Seed note helpers")
    return root


@pytest.mark.parametrize(("drop_render_comment", "drop_test_description", "expected"), [
    (True, False, "notes.py: render"),
    (False, True, "test_notes.py: test_parse"),
    (False, False, None),
])
def test_stop_checks_edited_python_files(repository, tmp_path, drop_render_comment, drop_test_description, expected):
    """종료 훅은 편집 범위를 벗어난 주석 삭제나 새 테스트의 필수 설명 누락을 지적한다."""
    # given
    state = tmp_path / "state"
    run_hook("UserPromptSubmit", repository, state)
    edited = SOURCE.replace('    """Read the note."""\n', "").replace("return value\n", "return value.strip()\n")
    if drop_render_comment:
        edited = edited.replace("    # Each line ends with a newline.\n", "")
    test_source = TEST_SOURCE
    if drop_test_description:
        test_source = test_source.replace('    """문자열의 공백을 정리한다."""\n', "")
    (repository / "notes.py").write_text(edited, encoding="utf-8")
    (repository / "test_notes.py").write_text(test_source, encoding="utf-8")

    # when
    result = run_hook("Stop", repository, state)

    # then
    if expected:
        assert result["decision"] == "block"
        assert expected in result["reason"]
    else:
        assert result == {}


def test_stop_ignores_preexisting_edits(repository, tmp_path):
    """작업을 시작하기 전에 수정된 파일은 종료 훅이 건드리지 않는다."""
    # given
    state = tmp_path / "state"
    test_file = repository / "test_notes.py"
    test_file.write_text("def test_existing():\n    assert True\n", encoding="utf-8")
    run_hook("UserPromptSubmit", repository, state)

    # when
    result = run_hook("Stop", repository, state)

    # then
    assert result == {}


def test_stop_checks_documentation_for_an_explicit_export(repository, tmp_path):
    """명시적인 내보내기 목록에 새로 올린 함수에는 docstring이 필요하다."""
    # given
    state = tmp_path / "state"
    run_hook("UserPromptSubmit", repository, state)
    (repository / "api.py").write_text(
        '__all__ = ["fetch"]\n\ndef fetch():\n    return 1\n',
        encoding="utf-8",
    )

    # when
    result = run_hook("Stop", repository, state)

    # then
    assert result["decision"] == "block"
    assert "api.py: fetch" in result["reason"]
