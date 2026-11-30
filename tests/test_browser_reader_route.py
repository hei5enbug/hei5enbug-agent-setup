from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/aside-browser-tasks/SKILL.md"


def test_위임_한_줄을_제거해도_메인_세션의_조회_절차는_남는다():
    """조회 위임을 켜는 한 줄을 제거해도 기존 Agent와 REPL 조회 절차는 남는다."""
    # Given
    text = SKILL.read_text(encoding="utf-8")

    # When
    entry = [line for line in text.splitlines() if line.startswith("- Before a text-only fact lookup,")]
    baseline = text.replace("\n".join(entry) + "\n", "")

    # Then
    assert len(entry) == 1
    assert "#browser-fact-lookups" in entry[0]
    assert "browser-reader" not in baseline
    assert "## Agent recipe" in baseline
    assert "## REPL recipe" in baseline


@pytest.mark.parametrize("lookup_failed", [False, True])
def test_브라우저_조회_절차는_답과_출처_또는_마지막_40줄만_출력한다(tmp_path, lookup_failed):
    """성공하면 답과 출처만 출력하고 실패하면 진단의 마지막 40줄을 출력한다."""
    # Given
    aside = tmp_path / "aside"
    aside.write_text(
        """#!/bin/sh
case "$1" in
  exec)
    if [ "$DEMO_LOOKUP_FAIL" = 1 ]; then
      i=1
      while [ "$i" -le 45 ]; do
        printf 'diagnostic %s\\n' "$i"
        i=$((i + 1))
      done
      exit 1
    fi
    printf 'tool trace\\ncreated new session: demo-session\\n'
    ;;
  repl)
    case "$2" in
      *"messages('demo-session'"*) printf 'Open https://example.com/tracker/ABC-123\\n' ;;
      *) exit 2 ;;
    esac
    ;;
  *) exit 2 ;;
esac
""",
        encoding="utf-8",
    )
    aside.chmod(0o755)
    section = SKILL.read_text(encoding="utf-8").split("## Agent recipe\n", 1)[1]
    recipe = re.search(r"```bash\n(.*?)\n```", section, re.DOTALL)[1]
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.defpath}", "TMPDIR": str(tmp_path),
           "DEMO_LOOKUP_FAIL": "1" if lookup_failed else "0"}

    # When
    result = subprocess.run(["bash", "-c", recipe], env=env, capture_output=True, text=True, check=True, timeout=5)

    # Then
    if lookup_failed:
        assert result.stdout.splitlines() == ["aside exec failed (session none):", *(
            f"diagnostic {index}" for index in range(6, 46)
        )]
    else:
        assert result.stdout == "Open https://example.com/tracker/ABC-123\n"
