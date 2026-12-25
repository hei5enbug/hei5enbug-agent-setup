from __future__ import annotations

import time
import unittest
from unittest.mock import patch

import test_refresh_busy_sessions as busy
from test_orca_plugin_refresh import FINISHED_TURN, assistant_record, refresh, result_record, terminal, tool_use, turn_end, user_record
from test_refresh_busy_sessions import HANDLE, PERMISSION, PLACEHOLDER, RELOADED, BusyCase

import refresh_origin

setUpModule = busy.setUpModule
tearDownModule = busy.tearDownModule

FOREVER = 10**6
OWING_END = [assistant_record(tool_use("Bash", command="sleep 600", run_in_background=True)),
             result_record("Command running in background with ID: bg1"), assistant_record(), turn_end()]


class UnreachedBusySessionTest(BusyCase):
    def hand_over(self, fake):
        """`apply` whose time is already up, so the session is handed to the helper before its first check."""
        result = self.apply(fake, seconds=0)
        self.assertEqual(([], []), (fake.sent, fake.keystrokes))
        return result

    def finish_after(self, fake, path, passes, *records):
        seen = []

        def sleep(seconds):
            seen.append(seconds)
            time.sleep(0.01)
            if len(seen) == passes:
                fake.busy[HANDLE] = 0
                self.append(path, *records)

        return sleep

    def test_시간_안에_차례가_오지_않은_바쁜_세션에는_도우미가_쉬기를_기다리지_않고_명령을_한_번씩_대기열에_넣는다(self):
        """term_demo-a: apply의 시간이 끝나 한 번도 점검하지 못한 바쁜 세션에 도우미가 차례가 진행 중일 때 /reload-plugins와 /compact를 한 번씩 넣는다."""
        # Given
        self.running(digest="old")
        fake = self.orca([terminal(HANDLE, "claude")], busy={HANDLE: FOREVER})
        result = self.hand_over(fake)

        # When
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 0.5):
            self.helper(fake, result["run_id"])

        # Then
        self.assertEqual([(HANDLE, "/reload-plugins"), (HANDLE, "/compact")], fake.sent)

    def test_대화상자가_열려_있으면_도우미는_입력하지_않고_닫히면_차례_중에_대기열에_넣는다(self):
        """term_demo-a: 점검하지 못한 바쁜 세션에 권한 대화상자가 열려 있는 동안 아무 키도 보내지 않고, 닫히면 차례가 진행 중이어도 /reload-plugins를 한 번 넣는다."""
        # Given
        self.running()
        fake = self.orca([terminal(HANDLE, "claude")], screens={HANDLE: PERMISSION}, busy={HANDLE: FOREVER})
        result = self.hand_over(fake)
        while_open = []

        def sleep(seconds):
            time.sleep(0.01)
            while_open.append(len(fake.sent) + len(fake.keystrokes))
            if len(while_open) == 5:
                fake.screens[HANDLE] = list(busy.CLAUDE_EMPTY)

        # When
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 1):
            self.helper(fake, result["run_id"], sleep=sleep)

        # Then
        self.assertEqual([0] * 5, while_open[:5])
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)

    def test_되돌릴_수_없는_붙여넣기는_차례가_끝난_뒤에도_도우미가_지우지_않는다(self):
        """term_demo-a: 점검하지 못한 바쁜 세션의 줄에 붙여넣기 자리표시자가 있으면 차례가 끝나 쉬게 되어도 도우미는 지우거나 보내지 않고 input_not_restorable로 건너뛴다."""
        # Given
        path = self.running()
        fake = self.orca([terminal(HANDLE, "claude")], typed={HANDLE: PLACEHOLDER}, busy={HANDLE: FOREVER},
                         on_send=lambda orca, handle, text: self.append(path, RELOADED))
        result = self.hand_over(fake)

        # When
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 0.5):
            status = self.helper(fake, result["run_id"], sleep=self.finish_after(fake, path, 5, assistant_record(), turn_end()))

        # Then
        self.assertEqual((PLACEHOLDER, [], []), (fake.draft(HANDLE), fake.sent, fake.keystrokes))
        self.assertEqual(("skipped", "input_not_restorable"), (status["sessions"][0]["status"], status["sessions"][0]["detail"]))

    def test_되돌릴_수_없는_붙여넣기가_남은_채_차례가_끝나지_않으면_한도에서_input_not_restorable로_알린다(self):
        """term_demo-a: 붙여넣기 자리표시자가 있는 바쁜 세션이 한도까지 계속 진행 중이면 지우지 않고 input_not_restorable로 건너뛴다."""
        # Given
        self.running()
        fake = self.orca([terminal(HANDLE, "claude")], typed={HANDLE: PLACEHOLDER}, busy={HANDLE: FOREVER})
        result = self.hand_over(fake)

        # When
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 0.5):
            status = self.helper(fake, result["run_id"])

        # Then
        self.assertEqual((PLACEHOLDER, [], []), (fake.draft(HANDLE), fake.sent, fake.keystrokes))
        self.assertEqual(("skipped", "input_not_restorable"), (status["sessions"][0]["status"], status["sessions"][0]["detail"]))

    def test_24시간_넘게_지시가_없던_세션도_대기열에_넣을_수_있으면_묻지_않고_도우미가_넣는다(self):
        """term_demo-a: 마지막 지시가 24시간을 넘은 바쁜 세션을 시간 안에 점검하지 못해도 질문 없이 도우미가 /reload-plugins를 넣는다."""
        # Given
        self.running()
        fake = self.orca([terminal(HANDLE, "claude")], busy={HANDLE: FOREVER})

        # When
        with patch.object(refresh_origin, "last_prompt_at", return_value=time.time() - 2 * refresh_origin.STALE_SECONDS), \
                patch.object(refresh, "FOLLOW_UP_SECONDS", 0.5):
            result = self.hand_over(fake)
            status = self.helper(fake, result["run_id"])

        # Then
        self.assertEqual([], result["questions"])
        self.assertEqual([], [item for item in status.get("questions") or [] if "wait" in [option["choice"] for option in item["options"]]])
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)

    def test_첫_명령을_넣은_뒤_차례가_백그라운드_작업을_남기고_끝나면_compact를_넣지_않는다(self):
        """term_demo-a: /reload-plugins를 넣자마자 차례가 백그라운드 작업을 남기고 끝나면 /compact는 대기열에 넣지 않고 남긴다."""
        # Given
        path = self.running(records=[*FINISHED_TURN, user_record("빌드")], digest="old")
        fake = self.orca([terminal(HANDLE, "claude")], busy={HANDLE: FOREVER},
                         on_send=lambda orca, handle, text: self.append(path, *OWING_END))

        # When
        result = self.apply(fake)

        # Then
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)
        self.assertEqual(["reload"], result["sessions"][0]["queued"])


if __name__ == "__main__":
    unittest.main()
