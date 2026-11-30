from datetime import date
from pathlib import Path


def test_개발_용어집의_출처는_2025년_6월까지의_자료를_사용한다():
    """개발 용어집의 모든 항목은 2025년 6월까지의 출처를 기록한다."""
    # Given
    glossary = Path(__file__).resolve().parents[1] / "instructions/development-glossary.md"
    cutoff = date(2025, 6, 30)
    table_rows = [line for line in glossary.read_text(encoding="utf-8").splitlines() if line.startswith("|")]
    entries = table_rows[2:]

    # When
    source_months = [date.fromisoformat(row.split("|")[-2].split()[-1] + "-01") for row in entries]

    # Then
    assert source_months
    assert max(source_months) <= cutoff
