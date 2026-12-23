"""Typed Claude Code input is set aside with Ctrl+S, and Claude Code gives it back on the command's submit."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from unittest.mock import patch

from test_orca_plugin_refresh import DriveTest, FakeOrca, refresh, terminal

import refresh_core
import refresh_sessions
import refresh_stash

HANDLE = "term_claude"
PASTED = "[Pasted text #1 +3 lines] 이 로그에서 원인을 찾아 줘"


class StashDriveTest(DriveTest):
    def setUp(self):
        super().setUp()
        for name in ("STASH_SETTLE_SECONDS", "STASH_RESTORE_SECONDS"):
            patcher = patch.object(refresh_stash, name, 0)
            patcher.start()
            self.addCleanup(patcher.stop)
        unread = patch.object(refresh_stash, "read_composer_record", return_value=None)
        unread.start()
        self.addCleanup(unread.stop)

    def session(self, typed, *, safe=True, ctrl_s_works=True, restores=True):
        """A Claude Code session whose stash follows Claude Code 2.1.354: Ctrl+S on typed input empties the line, and
        the next submit puts the stashed text back."""
        stash: dict[str, str] = {}

        def on_keys(fake, handle, text):
            if text == refresh_stash.STASH_KEY:
                fake.typed[handle] = fake.typed[handle][: -len(text)]
                if ctrl_s_works and fake.typed[handle]:
                    stash[handle], fake.typed[handle] = fake.typed[handle], ""

        def on_send(fake, handle, text):
            self.simulate(fake, handle, text)
            if restores and handle in stash:
                fake.typed[handle] = stash.pop(handle)

        fake = FakeOrca([terminal(HANDLE, "claude")], typed={HANDLE: typed}, on_send=on_send)
        fake.on_keys = on_keys
        safe_patch = patch.object(refresh_stash, "stash_safe", return_value=safe)
        safe_patch.start()
        self.addCleanup(safe_patch.stop)
        return fake

    def run_refresh(self, fake):
        self.write_marker(HANDLE, "claude", digest="old")
        sessions = refresh.plan_sessions(fake, self.state, "auto", [])
        with patch.object(refresh.time, "sleep", lambda seconds: None):
            refresh.drive(fake, sessions, self.state, time.time() + 1, sleep=lambda seconds: None)
        return sessions[0]

    def test_붙여넣은_여러_줄_입력도_보관했다가_명령_뒤에_그대로_돌려받는다(self):
        """다시 칠 수 없는 붙여넣기 입력도 지우지 않고 Ctrl+S로 보관해 reload와 compact를 보내고, 돌아온 글을 확인한다."""
        # Given
        fake = self.session(PASTED)

        # When
        entry = self.run_refresh(fake)

        # Then
        self.assertEqual(["/reload-plugins", "/compact"], [text for _, text in fake.sent])
        self.assertEqual([refresh_stash.STASH_KEY] * 2, [text for _, text in fake.keystrokes])
        self.assertEqual(("done", "restored"), (entry["status"], entry.get("input")))
        self.assertEqual(PASTED, fake.draft(HANDLE))

    def test_보관된_글이_있을_수_있으면_Ctrl_S를_누르지_않는다(self):
        """기록이 보관된 글을 배제하지 못하면 사용자의 보관 글을 덮어쓰지 않도록 Ctrl+S를 보내지 않고 기존 경로를 따른다."""
        # Given
        fake = self.session(PASTED, safe=False)

        # When
        entry = self.run_refresh(fake)

        # Then
        self.assertNotIn(refresh_stash.STASH_KEY, [text for _, text in fake.keystrokes])
        self.assertEqual("cleared", entry.get("input"))

    def test_Ctrl_S가_듣지_않으면_기존_방식으로_지웠다가_되돌린다(self):
        """키 설정으로 Ctrl+S가 꺼져 있어도 한 줄 입력은 기존처럼 지운 뒤 보내고 그대로 되돌린다."""
        # Given
        fake = self.session("쓰던 질문", ctrl_s_works=False)

        # When
        entry = self.run_refresh(fake)

        # Then
        keys = [text for _, text in fake.keystrokes]
        self.assertIn(refresh_sessions.BACKSPACE, keys[keys.index(refresh_stash.STASH_KEY):])
        self.assertEqual(("done", "restored"), (entry["status"], entry.get("input")))
        self.assertEqual("쓰던 질문", fake.draft(HANDLE))

    def test_돌려받지_못하면_실패로_알리고_되찾는_방법을_남긴다(self):
        """명령 뒤에 보관한 글이 돌아오지 않으면 성공으로 보고하지 않고, Ctrl+S로 되찾으라는 안내를 남긴다."""
        # Given
        fake = self.session(PASTED, restores=False)

        # When
        entry = self.run_refresh(fake)

        # Then
        self.assertEqual(("failed", "input_stash_restore_unconfirmed", "stashed"), (entry["status"], entry["detail"], entry["input"]))
        self.assertEqual("press_ctrl_s_on_empty_input_to_restore", entry["note"])


def test_보관된_글이_없다고_적힌_현재_기록만_Ctrl_S를_허용한다(tmp_path):
    """기록이 없거나, 이전 형식이거나, 보관 글이 있을 수 있다고 적혀 있으면 허용하지 않는다."""
    # Given
    def record(**fields):
        return {"session_id": "demo", "written_at": "2026-12-23T00:00:00+00:00", "typed_length": 4,
                "typed_sha256": hashlib.sha256(b"demo").hexdigest(), "suggestion_sha256": None, **fields}

    cases = [None, record(), record(stash_possible=True), record(stash_possible=False)]

    # When
    verdicts = []
    for value in cases:
        with patch.object(refresh_stash, "read_composer_record", return_value=value):
            verdicts.append(refresh_stash.stash_safe("term_demo"))

    # Then
    assert verdicts == [False, False, False, True]


def test_건너뛴_항목도_돌려받지_못하면_실패로_알린다():
    """기한에 걸려 건너뛴 항목도 보관한 입력이 돌아오지 않으면 실패와 되찾는 방법을 남긴다."""
    # Given
    fake = FakeOrca([terminal(HANDLE, "claude")])
    entry = {"handle": HANDLE, "host": "claude", "status": "skipped", "detail": "deadline_reached", "input_stashed": PASTED}

    # When
    with patch.object(refresh_stash, "STASH_RESTORE_SECONDS", 0):
        waiting = refresh_stash.confirm_stash(fake, entry)

    # Then
    assert not waiting
    assert (entry["status"], entry["detail"], entry["input"]) == ("failed", "input_stash_restore_unconfirmed", "stashed")
