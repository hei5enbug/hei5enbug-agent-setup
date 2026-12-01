import re
from pathlib import Path


def test_issue_handoff_uses_shared_terminal_and_cleanup_rules() -> None:
    """이슈 인계의 터미널 시작과 소유권, 결과 회신에는 공통 규칙을 적용한다."""
    # given
    skill = Path(__file__).resolve().parents[1]
    reference = skill / "references" / "delegation.md"
    shared = skill.parents[1] / "instructions" / "cross-repository.md"
    required_links = {
        "Find the delegate": "starting-an-agent-in-a-terminal",
        "Hand off": "handoff-for-one-result",
        "Report back": "handoff-for-one-result",
    }

    # when
    parts = re.split(r"^## (.+)\n", reference.read_text(encoding="utf-8"), flags=re.MULTILINE)
    sections = dict(zip(parts[1::2], parts[2::2]))

    # then
    for section, anchor in required_links.items():
        links = re.findall(r"\]\(([^)#]+)#([^)]*)\)", sections[section])
        assert (shared, anchor) in {((reference.parent / path).resolve(), fragment) for path, fragment in links}
    assert "orca terminal create" not in sections["Find the delegate"]
    assert '--body "<issue link>"' not in sections["Report back"]
