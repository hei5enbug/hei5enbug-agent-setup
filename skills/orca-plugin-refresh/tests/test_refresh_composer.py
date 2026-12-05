from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest

from test_orca_plugin_refresh import FakeOrca, terminal
from test_refresh_resume import HANDLE, SESSION_ID, ResumeCase

import refresh_composer
import refresh_core
import refresh_process
import refresh_sessions


SUGGESTION = "run the tests"


def write_record(root, typed="", suggestion=SUGGESTION, written_at="2026-12-04T00:00:02+00:00", session=SESSION_ID):
    def sha(value):
        return hashlib.sha256(value.encode()).hexdigest()

    refresh_core.save_json(Path(root) / "hei5enbug-agent-setup" / "composer" / f"{SESSION_ID}.json", {
        "session_id": session, "written_at": written_at, "typed_length": len(typed),
        "typed_sha256": sha(typed), "suggestion_sha256": sha(suggestion),
    })


class ComposerCase(ResumeCase):
    def setUp(self):
        super().setUp()
        system = replace(self.processes.system(), started_at=lambda pid: 1796342400.0)
        self.enterContext(patch.object(refresh_composer, "ProcessOs", return_value=system))

    def test_제안과_입력이_같아도_사용자가_쓴_글을_키를_보내지_않고_보호한다(self):
        # given
        self.fake.typed[HANDLE] = SUGGESTION
        write_record(self.temp.name, typed=SUGGESTION)

        # when
        result = self.resume()

        # then
        self.assertEqual(result["sessions"][0]["detail"], "unsent_input")
        self.assertEqual(self.fake.keystrokes, [])
        self.assertEqual(self.fake.draft(HANDLE), SUGGESTION)

    def test_제안과_입력을_구분할_수_없으면_확인한_뒤_재개한다(self):
        # given
        self.fake.ghosts[HANDLE] = SUGGESTION
        write_record(self.temp.name)
        keys = self.fake.keystrokes

        # when
        result = self.resume()

        # then
        self.assertEqual(result["sessions"][0]["status"], "done")
        self.assertTrue(keys)
        self.assertEqual(keys[::2], [(HANDLE, "x")] * (len(keys) // 2))
        self.assertEqual(keys[1::2], [(HANDLE, "\x7f")] * (len(keys) // 2))
        self.assertEqual(self.exits(), ["/exit"])

    def test_시작보다_오래된_기록이면_기존_확인_키를_보낸다(self):
        # given
        self.fake.ghosts[HANDLE] = SUGGESTION
        write_record(self.temp.name, written_at="2026-12-03T23:59:59+00:00")
        entry = {"handle": HANDLE, "host": "claude", "draft_seen": (SUGGESTION, 0.0)}

        # when
        reason, _ = refresh_sessions.input_ready(self.fake, entry)

        # then
        self.assertIsNone(reason)
        self.assertEqual(self.fake.keystrokes, [(HANDLE, "x"), (HANDLE, "\x7f")])

    def test_기록_갱신에_실패하면_이전_제안과_같은_입력도_보호한다(self):
        # given
        write_record(self.temp.name)
        self.fake.typed[HANDLE] = SUGGESTION

        # when
        result = self.resume()

        # then
        self.assertEqual(result["sessions"][0]["detail"], "unsent_input")
        self.assertEqual(self.exits(), [])
        self.assertEqual(self.fake.draft(HANDLE), SUGGESTION)


@pytest.mark.parametrize(("draft", "typed", "written_at", "session", "expected", "waits"), [
    pytest.param("", "", "2026-12-04T00:00:02+00:00", SESSION_ID, "empty", [], id="화면과 기록 모두 비어 있으면 입력이 없다"),
    pytest.param(SUGGESTION, "", "2026-12-04T00:00:02+00:00", SESSION_ID, "unknown", [5.0], id="제안과 입력을 구분할 수 없으면 미확인이다"),
    pytest.param(SUGGESTION, SUGGESTION, "2026-12-04T00:00:02+00:00", SESSION_ID, "text", [], id="제안과 같아도 사용자가 썼으면 입력이다"),
    pytest.param("[Pasted text #1 +12 lines]", None, None, None, "text", [], id="기록 없이도 붙여넣기 표시는 입력이다"),
    pytest.param("[Image #1]", None, None, None, "text", [], id="기록 없이도 이미지 표시는 입력이다"),
    pytest.param("demo\ntext", None, None, None, "text", [], id="기록 없이도 여러 줄은 입력이다"),
    pytest.param(SUGGESTION, "", "2026-12-03T23:59:59+00:00", SESSION_ID, "unknown", [5.0], id="프로세스보다 오래된 기록은 무시한다"),
    pytest.param(SUGGESTION, "", "2026-12-04T00:00:02+00:00", "other-session", "unknown", [5.0], id="다른 대화 기록은 무시한다"),
    pytest.param("demo draft", SUGGESTION, "2026-12-04T00:00:02+00:00", SESSION_ID, "unknown", [5.0], id="둘째 확인에도 해시가 다르면 입력을 판정하지 못한다"),
    pytest.param("", SUGGESTION, "2026-12-04T00:00:02+00:00", SESSION_ID, "unknown", [5.0], id="빈 줄과 입력 기록이 어긋나면 입력을 판정하지 못한다"),
])
def test_읽기_전용_판정은_키를_보내지_않는다(tmp_path, monkeypatch, draft, typed, written_at, session, expected, waits):
    # given
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    marker = {"host": "claude", "transcript_path": f"/tmp/work/{SESSION_ID}.jsonl"}
    system = refresh_process.ProcessOs(
        list_processes=lambda: [(123, "claude")],
        read_args=lambda pid: (["claude"], {"ORCA_TERMINAL_HANDLE": HANDLE}),
        exe_path=lambda pid: "/tmp/work/claude",
        started_at=lambda pid: 1796342400.0,
    )
    if typed is not None:
        write_record(tmp_path, typed, written_at=written_at, session=session)
    fake = FakeOrca([terminal(HANDLE, "claude")], typed={HANDLE: draft})
    delays = []

    # when
    state = refresh_composer.read_claude_draft(fake, HANDLE, delays.append, marker=marker, system=system)

    # then
    assert state == expected
    assert delays == waits
    assert fake.keystrokes == []
