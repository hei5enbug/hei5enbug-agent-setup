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


def run_hook(event, root, state, host="claude", **fields):
    hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]
    command = next(
        (hook["command"] for group in hooks.get(event, []) for hook in group["hooks"]
         if hook["command"].endswith("code_comment_hook.py")),
        None,
    )
    if command is None:
        return {}
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN), "XDG_STATE_HOME": str(state)}
    if host == "codex":
        env["PLUGIN_ROOT"] = str(PLUGIN)
    result = subprocess.run(
        command, shell=True, cwd=root, capture_output=True, text=True, check=True,
        env=env,
        input=json.dumps({"hook_event_name": event, "cwd": str(root), "session_id": "demo-turn", **fields}),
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


@pytest.mark.parametrize(("host", "retained_body"), [
    ("claude", '    line = line.rstrip("\\r\\n")\n    try:\n        return json.loads(line)\n'
     '    except json.JSONDecodeError as error:\n        return json.loads(line[:error.pos] + "]")\n'),
    ("codex", '    line = line.rstrip("\\r\\n")\n    try:\n        return json.loads(line)\n'
     '    except json.JSONDecodeError:\n        return _parse_legacy_trailing_comma(line)\n'),
])
def test_stop_flags_the_docstring_left_in_each_retained_parser(repository, tmp_path, host, retained_body):
    """두 호스트의 보존된 파서처럼 편집한 내부 함수에 docstring이 남으면 종료 훅이 지적한다."""
    # given
    state = tmp_path / "state"
    source = repository / "note_lines.py"
    parser = 'def parse_line(line: str) -> list[str]:\n    """Parse a line of note fields."""\n'
    formatter = "\n\ndef format_line(fields):\n    # Compact output keeps each note short.\n    return json.dumps(fields)\n"
    seed = 'import json\n\n__all__ = []\n\n'
    source.write_text(seed + parser + "    # The interchange format uses a JSON array.\n"
                      "    return json.loads(line)\n" + formatter, encoding="utf-8")
    git(repository, "add", "note_lines.py")
    git(repository, "commit", "-qm", "Seed the legacy parser")
    run_hook("UserPromptSubmit", repository, state, host)
    source.write_text(seed + parser + retained_body + formatter, encoding="utf-8")

    # when
    result = run_hook("Stop", repository, state, host)

    # then
    assert result.get("decision") == "block"
    assert "note_lines.py: parse_line" in result["reason"]
    assert "format_line" not in result["reason"]


def test_stop_checks_nested_and_block_comments_without_touching_siblings(repository, tmp_path):
    """수정한 메서드와 중첩 함수 및 모듈 블록의 설명만 지적하고 인접 함수의 설명은 보존한다."""
    # given
    state = tmp_path / "state"
    source = repository / "notes.py"
    initial = '''__all__: list[str] = []


class Catalog:
    def lookup(self):
        # The old catalog returns a flag.
        return True  # noqa: E501

    def untouched(self):
        # This method is outside the task.
        return 1


def outer():
    """Outer behavior stays the same."""
    def inner():
        """Get the old size."""
        return 4
    return inner()


if True:
    # Use the initial catalog size.
    size = 4
'''
    source.write_text(initial, encoding="utf-8")
    git(repository, "commit", "-qam", "Seed scoped comments")
    run_hook("UserPromptSubmit", repository, state)
    source.write_text(
        initial.replace("return True", "return False").replace("return 4", "return 5").replace("size = 4", "size = 5")
        + "\n\n# Set the display name.\nname = 'demo'\n",
        encoding="utf-8",
    )

    # when
    result = run_hook("Stop", repository, state)

    # then
    assert result.get("decision") == "block"
    assert "Catalog.lookup" in result["reason"]
    assert "outer.inner" in result["reason"]
    assert "notes.py:23" in result["reason"]
    assert "notes.py:27" in result["reason"]
    assert "untouched" not in result["reason"]
    assert "notes.py: outer " not in result["reason"]
    assert "noqa" not in result["reason"]


def test_stop_keeps_public_and_required_text_and_skips_unknown_exports(repository, tmp_path):
    """문서화된 API와 내보낸 API의 docstring, 도구 지시문, 테스트 표시는 허용하고 내보내기 목록이 없으면 판단을 보류한다."""
    # given
    state = tmp_path / "state"
    run_hook("UserPromptSubmit", repository, state)
    docs = repository / "docs"
    docs.mkdir()
    (docs / "api.md").write_text("# Catalog API\n\nCall \x60api.documented()\x60.\n",
                                 encoding="utf-8")
    (repository / "api.py").write_text(
        '__all__ = ["public"]\n\n'
        'def public():\n    """Return the catalog."""\n    return 1\n\n'
        'def documented():\n    """Return the name described in the API guide."""\n    return "note"\n\n'
        'def internal():\n    # fmt: off\n    return 2  # noqa: E501\n',
        encoding="utf-8",
    )
    (repository / "notes.py").write_text(SOURCE.replace("return value\n", "return value.strip()\n"), encoding="utf-8")
    (repository / "test_notes.py").write_text("__all__ = []\n\n" + TEST_SOURCE, encoding="utf-8")

    # when
    result = run_hook("Stop", repository, state)

    # then
    assert result == {}


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_stop_rechecks_partial_correction_without_repeating_unchanged_feedback(repository, tmp_path, host):
    """종료 훅은 일부만 고친 상태를 다시 검사하고 같은 상태에서 같은 지적을 반복하지 않는다."""
    # given
    state = tmp_path / "state"
    filename = repository / "internal.py"
    initial = '__all__ = []\n\ndef fetch():\n    """Get an item."""\n    # An internal note.\n    return 1\n'
    filename.write_text(initial, encoding="utf-8")
    git(repository, "add", "internal.py")
    git(repository, "commit", "-qm", "Seed an internal helper")
    run_hook("UserPromptSubmit", repository, state, host)
    edited = initial.replace("return 1", "return 2")
    filename.write_text(edited, encoding="utf-8")
    first = run_hook("Stop", repository, state, host)
    if host == "codex" and first.get("reason"):
        run_hook("UserPromptSubmit", repository, state, host, prompt=first["reason"])
    partial = edited.replace("    # An internal note.\n", "")
    filename.write_text(partial, encoding="utf-8")

    # when
    partial_result = run_hook("Stop", repository, state, host, stop_hook_active=True)
    repeated = run_hook("Stop", repository, state, host, stop_hook_active=True)
    filename.write_text(partial.replace('    """Get an item."""\n', ""), encoding="utf-8")
    corrected = run_hook("Stop", repository, state, host, stop_hook_active=True)

    # then
    assert first.get("decision") == "block"
    assert partial_result.get("decision") == "block"
    assert "internal.py: fetch" in partial_result["reason"]
    assert repeated == {}
    assert corrected == {}
