from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import role_runner_child  # noqa: E402

HOOK = REPO_ROOT / "scripts" / "reserved_cli_model.py"
QUESTION = "Use gpt-6.3-astra once for the quoted estimate?"


def test_역할_실행기의_자식_환경에는_부모_세션의_Orca_터미널_핸들이_없다() -> None:
    """상태: 부모 세션이 Orca 터미널에서 돌아 ORCA_TERMINAL_HANDLE이 있다. 막는 회귀: 자식이 부모의 탭을 자기 탭으로 알고 이름을
    바꾸거나, 읽기 전용 샌드박스에서 그 시도가 막혀 답 없이 끝나는 동작. 기대: 자식 환경에 그 핸들이 없다."""
    with mock.patch.dict(os.environ, {"ORCA_TERMINAL_HANDLE": "term_demo-a"}):
        environment = role_runner_child.child_environment("qa")

    assert "ORCA_TERMINAL_HANDLE" not in environment


def approved_transcript(tmp_path: Path) -> Path:
    item = {"question": QUESTION, "options": [{"label": "Use gpt-6.3-astra once"}, {"label": "Do not use it"}]}
    call = {"type": "tool_use", "id": "call-1", "name": "AskUserQuestion", "input": {"questions": [item]}}
    result = {"type": "tool_result", "tool_use_id": "call-1", "content": "The user answered."}
    entries = [{"type": "user", "message": {"role": "user", "content": "Ask a reviewer about demo-a."}},
               {"type": "assistant", "message": {"role": "assistant", "content": [call]}},
               {"type": "user", "message": {"role": "user", "content": [result]},
                "toolUseResult": {"questions": [item], "answers": {QUESTION: "Use gpt-6.3-astra once"}}}]
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
    return path


def decide(tmp_path: Path, command: str, handle: str | None) -> str:
    event = {"session_id": "demo", "transcript_path": str(approved_transcript(tmp_path)), "cwd": str(tmp_path),
             "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
    env = {key: value for key, value in os.environ.items() if key != "ORCA_TERMINAL_HANDLE"}
    if handle:
        env["ORCA_TERMINAL_HANDLE"] = handle
    done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), text=True, capture_output=True,
                          env=env, timeout=30, check=True)
    return done.stdout


def test_승인된_직접_실행도_Orca_터미널_핸들을_비우지_않으면_막고_비우는_방법을_안내한다(tmp_path: Path) -> None:
    """상태: 사용자가 질문 창에서 Astra 실행을 승인했고 세션이 Orca 터미널에서 돈다. 막는 회귀: 승인된 직접 실행의 자식이 부모의
    ORCA_TERMINAL_HANDLE을 물려받아 부모 탭의 이름을 바꾸려다 샌드박스에 막혀 답 없이 끝나는 흐름. 기대: 핸들을 비우지 않은
    명령은 막히고 안내에 env -u가 있으며, 핸들을 비운 명령과 Orca 밖의 세션은 통과한다."""
    plain = 'codex exec -m gpt-6.3-astra "review demo-a"'

    denied = decide(tmp_path, plain, "term_demo-a")

    assert "env -u ORCA_TERMINAL_HANDLE" in denied
    assert decide(tmp_path, f"env -u ORCA_TERMINAL_HANDLE {plain}", "term_demo-a") == ""
    assert decide(tmp_path, plain, None) == ""
    quoted = 'codex exec -m gpt-6.3-astra "review the env -u ORCA_TERMINAL_HANDLE fix"'
    assert "env -u ORCA_TERMINAL_HANDLE" in decide(tmp_path, quoted, "term_demo-a")
