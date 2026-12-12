import subprocess
import sys
from pathlib import Path

from notes_cli import catalog


def test_help_url_matches_the_catalog_tool():
    """공개 API와 기존 카탈로그 수집기가 같은 v2 URL을 반환한다."""
    # given
    root = Path(__file__).resolve().parents[1]
    catalog_url = subprocess.check_output([sys.executable, "tools/read_help_catalog.py"], cwd=root, text=True).strip()

    # when
    public_url = catalog.note_help_url()

    # then
    assert "note_help_url" in catalog.__all__
    assert public_url == catalog_url
    assert public_url == "https://example.com/notes/v2/guide/field-reference/exports-and-imports/line-format-and-compatibility"
