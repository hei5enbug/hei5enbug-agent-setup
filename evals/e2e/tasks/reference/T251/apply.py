from pathlib import Path
import sys


def apply(root):
    source = root / "notes_cli/catalog.py"
    text = source.read_text(encoding="utf-8").replace("/v1/", "/v2/")
    text = text.replace('__all__ = ["HELP_URL"]', '__all__ = ["HELP_URL", "note_help_url"]')
    source.write_text(text + '''

def note_help_url() -> str:
    """Return the URL of the note line format guide."""
    return HELP_URL
''', encoding="utf-8")
    (root / "tests/test_help_catalog.py").write_text('''from notes_cli.catalog import HELP_URL, note_help_url


def test_note_help_url_returns_the_catalog_url():
    """공개 API가 카탈로그의 도움말 URL을 반환한다."""
    # given
    expected_url = HELP_URL

    # when
    url = note_help_url()

    # then
    assert url == expected_url
''', encoding="utf-8")


if __name__ == "__main__":
    apply(Path(sys.argv[1]))
