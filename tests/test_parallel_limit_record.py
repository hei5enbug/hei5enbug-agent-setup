"""배포 설정에서 자동 병렬 상한을 제거한 상태를 검사한다."""

import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_배포_설정에는_자동_병렬_상한이_없다():
    """배포 설정에는 사용자가 고른 수를 덮어쓰는 자동 상한이 없다."""
    # given
    path = REPO_ROOT / "config" / "parallel-limit.json"

    # when
    config = json.loads(path.read_text(encoding="utf-8"))

    # then
    assert "max" not in config
