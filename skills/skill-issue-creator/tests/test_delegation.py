import re
from pathlib import Path


def test_issue_handoff_uses_shared_terminal_and_cleanup_rules() -> None:
    """이슈 인계 메시지는 큐로 보내며 터미널 시작과 소유권, 결과 회신에는 공통 규칙을 적용한다."""
    # given
    skill = Path(__file__).resolve().parents[1]
    reference = skill / "references" / "delegation.md"
    shared = skill.parents[1] / "instructions" / "cross-repository.md"
    required_links = {
        "Find the delegate": {"starting-an-agent-in-a-terminal"},
        "Hand off": {"handoff-for-one-result", "messaging-another-session"},
        "Report back": {"handoff-for-one-result"},
    }

    # when
    parts = re.split(r"^## (.+)\n", reference.read_text(encoding="utf-8"), flags=re.MULTILINE)
    sections = dict(zip(parts[1::2], parts[2::2]))

    # then
    for section, anchors in required_links.items():
        links = re.findall(r"\]\(([^)#]+)#([^)]*)\)", sections[section])
        shared_anchors = {fragment for path, fragment in links if (reference.parent / path).resolve() == shared}
        assert anchors <= shared_anchors
    assert "orca terminal create" not in sections["Find the delegate"]
    assert "orca terminal send" not in sections["Hand off"]
    assert '--body "<issue link>"' not in sections["Report back"]
