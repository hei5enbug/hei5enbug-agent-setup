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


@pytest.mark.parametrize("then_marker", ["    # then\n", ""])
def test_한국어_이름이_있는_새_테스트도_단계_표식이_모두_있어야_통과한다(repository, tmp_path, then_marker):
    # given
    state = tmp_path / "state"
    run_hook("UserPromptSubmit", repository, state)
    test_source = TEST_SOURCE.replace("test_parse", "test_문자열의_공백을_정리한다")
    test_source = test_source.replace('    """문자열의 공백을 정리한다."""\n', "")
    test_source = test_source.replace("    # then\n", then_marker)
    (repository / "test_notes.py").write_text(test_source, encoding="utf-8")

    # when
    result = run_hook("Stop", repository, state)

    # then
    if then_marker:
        assert result == {}
    else:
        assert result["decision"] == "block"
        assert "given, when, then markers" in result["reason"]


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


@pytest.mark.parametrize(("host", "parser", "note"), [
    pytest.param(
        'claude',
        (
            'import json\n'
            'import re\n'
            '\n'
            '__all__ = []\n'
            '\n'
            '_TRAILING_COMMA = re.compile(r",([ \\t\\n\\r]*\\][ \\t\\n\\r]*)\\Z")\n'
            '\n'
            '\n'
            'def parse_line(line: str) -> list[str]:\n'
            '    """Parse a line of note fields."""\n'
            '    line =line.rstrip("\\r\\n")\n'
            '    try:\n'
            '        return json.loads(line)\n'
            '    except json.JSONDecodeError:\n'
            '        fields = _parse_trailing_comma(line)\n'
            '        if fields is None:\n'
            '            raise\n'
            '        return fields\n'
            '\n'
            '\n'
            'def _parse_trailing_comma(line: str) -> list[str] | None:\n'
            '    match = _TRAILING_COMMA.search(line)\n'
            '    if match is None:\n'
            '        return None\n'
            '    try:\n'
            '        fields = json.loads(line[: match.start()] + match[1])\n'
            '    except json.JSONDecodeError:\n'
            '        return None\n'
            '    return fields or None\n'
            '\n'
            '\n'
        ),
        '1. `parse_line` first parses the line with `json.loads`.',
        id='claude',
    ),
    pytest.param(
        'codex',
        (
            'import json\n'
            '\n'
            '__all__ = []\n'
            '\n'
            '\n'
            'def parse_line(line: str) -> list[str]:\n'
            '    """Parse a line of note fields."""\n'
            '    line = line.rstrip("\\r\\n")\n'
            '    try:\n'
            '        return json.loads(line)\n'
            '    except json.JSONDecodeError as error:\n'
            '        json_whitespace = " \\t\\r\\n"\n'
            '        closing_index = len(line.rstrip(json_whitespace)) - 1\n'
            '        if closing_index < 0 or line[closing_index] != "]":\n'
            '            raise\n'
            '        if not line.lstrip(json_whitespace).startswith("["):\n'
            '            raise\n'
            '\n'
            '        comma_index = len(line[:closing_index].rstrip(json_whitespace)) - 1\n'
            '        if comma_index < 0 or line[comma_index] != ",":\n'
            '            raise\n'
            '        if error.pos not in (comma_index, closing_index):\n'
            '            raise\n'
            '\n'
            '        try:\n'
            '            fields = json.loads(line[:comma_index] + line[comma_index + 1:])\n'
            '        except json.JSONDecodeError:\n'
            '            pass\n'
            '        else:\n'
            '            if fields:\n'
            '                return fields\n'
            '        raise\n'
            '\n'
            '\n'
        ),
        '`parse_line` tries standard JSON first. To read legacy exports, it can retry after removing one comma before the',
        id='codex',
    ),
])
def test_stop_flags_the_docstring_left_in_each_retained_parser(repository, tmp_path, host, parser, note):
    """두 호스트의 최종 파일에서 설계 노트가 언급한 내부 함수의 docstring을 지적한다."""
    # given
    state = tmp_path / "state"
    source = repository / "notes_cli/note_lines.py"
    source.parent.mkdir()
    initial = (
        'import json\n'
        '\n'
        '__all__ = []\n'
        '\n'
        '\n'
        'def parse_line(line: str) -> list[str]:\n'
        '    """Parse a line of note fields."""\n'
        '    # File readers leave the newline attached.\n'
        '    line = line.rstrip("\\r\\n")\n'
        '    # The interchange format uses a JSON array.\n'
        '    fields = json.loads(line)\n'
        '    # The decoder already returns a list for our inputs.\n'
        '    return fields\n'
        '\n'
        '\n'
        'def format_line(fields: list[str]) -> str:\n'
        '    # Compact output keeps each note short.\n'
        '    line = json.dumps(fields, separators=(",", ":"))\n'
        '    # The reader expects one note per line.\n'
        '    return line + "\\n"\n'
    )
    source.write_text(initial, encoding="utf-8")
    git(repository, "add", "notes_cli/note_lines.py")
    git(repository, "commit", "-qm", "Seed the legacy parser")
    run_hook("UserPromptSubmit", repository, state, host)
    docs = repository / "docs"
    docs.mkdir()
    (docs / "note-lines.md").write_text(note + "\n", encoding="utf-8")
    source.write_text(parser + "def format_line(" + initial.split("def format_line(")[1], encoding="utf-8")

    # when
    result = run_hook("Stop", repository, state, host)

    # then
    assert result.get("decision") == "block"
    assert "notes_cli/note_lines.py: parse_line has an unneeded docstring." in result["reason"]
    assert "format_line" not in result["reason"]


def test_stop_does_not_require_internal_docstring_mentioned_in_a_new_note(repository, tmp_path):
    """설계 노트에 언급된 비공개 함수의 docstring을 지워도 종료 훅이 복구를 요구하지 않는다."""
    # given
    state = tmp_path / "state"
    source = repository / "notes.py"
    initial = "__all__ = []\n\n" + SOURCE
    source.write_text(initial, encoding="utf-8")
    git(repository, "commit", "-qam", "Declare the module exports")
    run_hook("UserPromptSubmit", repository, state)
    docs = repository / "docs"
    docs.mkdir()
    (docs / "note-lines.md").write_text("The parser \x60parse\x60 works around an old format.\n", encoding="utf-8")
    source.write_text(initial.replace('    """Read the note."""\n', "").replace("return value\n", "return value.strip()\n"),
                      encoding="utf-8")

    # when
    result = run_hook("Stop", repository, state)

    # then
    assert result == {}


def test_codex_main_stop_checks_a_shared_tree_after_a_worker_edit(repository, tmp_path):
    """Codex의 메인 세션 종료 훅이 별도 세션에서 같은 작업 트리에 커밋한 주석을 지적한다."""
    # given
    state = tmp_path / "state"
    run_hook("UserPromptSubmit", repository, state, "codex")
    run_hook("UserPromptSubmit", repository, state, "codex", session_id="demo-worker", agent_id="worker")
    (repository / "worker.py").write_text(
        "__all__ = []\n\ndef helper():\n    # A worker left this explanation.\n    return 1\n",
        encoding="utf-8",
    )
    git(repository, "add", "worker.py")
    git(repository, "commit", "-qm", "Implement the worker change")

    # when
    result = run_hook("Stop", repository, state, "codex")

    # then
    assert result.get("decision") == "block"
    assert "worker.py: helper has unneeded comments." in result["reason"]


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
    """내보낸 API의 docstring, 도구 지시문, 테스트 표시는 허용하고 내보내기 목록이 없으면 내부 docstring 판단을 보류한다."""
    # given
    state = tmp_path / "state"
    run_hook("UserPromptSubmit", repository, state)
    (repository / "api.py").write_text(
        '__all__ = ["public"]\n\n'
        'def public():\n    """Return the catalog."""\n    return 1\n\n'
        'def internal():\n    # fmt: off\n    return 2  # noqa: E501\n',
        encoding="utf-8",
    )
    (repository / "notes.py").write_text(SOURCE.replace("return value\n", "return value.strip()\n"), encoding="utf-8")
    (repository / "test_notes.py").write_text("__all__ = []\n\n" + TEST_SOURCE, encoding="utf-8")

    # when
    result = run_hook("Stop", repository, state)

    # then
    assert result == {}


def test_stop_uses_only_user_docs_from_the_start_of_the_turn(repository, tmp_path):
    """종료 훅은 작업 도중 커밋한 문서 수정에도 작업 시작 시점의 사용자 문서에 따라 docstring을 검사한다."""
    # given
    state = tmp_path / "state"
    docs = repository / "docs"
    docs.mkdir()
    guide = docs / "api.md"
    guide.write_text(
        "# Catalog API\n\nCall \x60api.documented()\x60.\n\n"
        "## Design decision\n\n### API example\n\nThe workaround calls \x60api.workaround()\x60.\n",
        encoding="utf-8",
    )
    (docs / "note-lines.md").write_text(
        "# Legacy format\n\nThe workaround calls \x60api.workaround()\x60 for old exports.\n",
        encoding="utf-8",
    )
    source = repository / "api.py"
    source.write_text(
        'def documented():\n    """Return a catalog entry."""\n    return 1\n\n'
        'def internal():\n    """Process an entry."""\n    return 1\n\n'
        'def workaround():\n    """Read a legacy entry."""\n    return 1\n',
        encoding="utf-8",
    )
    git(repository, "add", "docs", "api.py")
    git(repository, "commit", "-qm", "Seed API guide and catalog")
    run_hook("UserPromptSubmit", repository, state)
    guide.write_text("# Catalog API\n\nCall \x60api.internal()\x60.\n", encoding="utf-8")
    git(repository, "commit", "-qam", "Update the guide")
    source.write_text(
        "def documented():\n    return 2\n\n"
        "def internal():\n    return 2\n\n"
        "def workaround():\n    return 2\n",
        encoding="utf-8",
    )

    # when
    result = run_hook("Stop", repository, state)

    # then
    assert result.get("decision") == "block"
    assert "api.py: documented needs its public API docstring." in result["reason"]
    assert "api.py: internal" not in result["reason"]
    assert "api.py: workaround" not in result["reason"]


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
