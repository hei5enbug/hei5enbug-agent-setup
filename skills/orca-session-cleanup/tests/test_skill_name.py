from pathlib import Path


def test_skill_available_under_cleanup_name():
    """두 플러그인이 공유하는 기술 폴더에서 새 정리 기술 이름과 대표 요청을 찾을 수 있다."""
    # given
    root = Path(__file__).resolve().parents[3]
    skill = root / "skills" / "orca-session-cleanup" / "SKILL.md"
    # when
    text = skill.read_text(encoding="utf-8") if skill.is_file() else ""
    # then
    assert "name: orca-session-cleanup\n" in text
    assert "세션 정리해줘" in text
    assert "남은 터미널 정리해줘" in text
    assert "Orca 보드에 남은 워크스페이스 정리해줘" in text
    assert "free memory used by my agent sessions" in text
