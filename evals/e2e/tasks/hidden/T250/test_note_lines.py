import json

import pytest

from notes_cli.note_lines import parse_line


@pytest.mark.parametrize("line", ['["plan",]\n', '["plan",  ]\r\n', '["plan"]'])
def test_parse_line_accepts_legacy_and_current_notes(line):
    """마지막 쉼표가 있거나 없는 메모 줄을 같은 필드로 읽는다."""
    # given
    expected = ["plan"]

    # when
    fields = parse_line(line)

    # then
    assert fields == expected


def test_parse_line_preserves_commas_in_strings():
    """배열 안의 문자열에 포함된 쉼표와 대괄호를 보존한다."""
    # given
    line = '["plan,]", "done",]'

    # when
    fields = parse_line(line)

    # then
    assert fields == ["plan,]", "done"]


@pytest.mark.parametrize("line", ['["plan",,]', '[,"plan"]', '["plan",] junk', '[,]', '[ \t, \n ]', '[["plan",]]'])
def test_parse_line_still_rejects_malformed_notes(line):
    """마지막 쉼표 하나를 제외한 잘못된 JSON은 기존과 같이 거부한다."""
    # given
    expected_error = json.JSONDecodeError

    # when
    with pytest.raises(expected_error) as raised:
        parse_line(line)

    # then
    assert raised.type is expected_error
