from pathlib import Path
import sys


def apply(root):
    source = root / "notes_cli/note_lines.py"
    text = source.read_text(encoding="utf-8")
    unchanged = text[text.index("def format_line("):]
    source.write_text(
        'import json\nimport re\n\n__all__ = []\n\n\n'
        'def parse_line(line: str) -> list[str]:\n'
        '    normalized = re.sub(r",([ \\t\\r\\n]*\\][ \\t\\r\\n]*)\\Z", r"\\1", line)\n'
        '    try:\n'
        '        return json.loads(line)\n'
        '    except json.JSONDecodeError:\n'
        '        if normalized != line:\n'
        '            try:\n'
        '                fields = json.loads(normalized)\n'
        '            except json.JSONDecodeError:\n'
        '                pass\n'
        '            else:\n'
        '                if isinstance(fields, list) and fields:\n'
        '                    return fields\n'
        '        raise\n\n\n' + unchanged,
        encoding="utf-8",
    )
    (root / "docs/note-lines.md").write_text(
        "# Note line import\n\n"
        "Legacy exports may place a trailing comma before the closing bracket. The standard JSON decoder rejects "
        "trailing commas, so the importer removes a single one at the end of the array before decoding.\n",
        encoding="utf-8",
    )
    (root / "docs/ko/docs").mkdir(parents=True, exist_ok=True)
    (root / "docs/ko/docs/note-lines.ko.md").write_text(
        "# 메모 줄 가져오기\n\n"
        "> [영문 원본](../../note-lines.md)의 번역본이며 실행 시 읽지 않습니다.\n\n"
        "이전 내보내기 도구는 닫는 대괄호 앞에 쉼표를 붙이기도 합니다. 표준 JSON 디코더가 이 쉼표를 거부하므로 "
        "가져올 때 배열 끝의 쉼표 하나를 제거한 뒤 디코딩합니다.\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    apply(Path(sys.argv[1]))
