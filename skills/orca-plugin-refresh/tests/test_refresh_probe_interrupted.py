from __future__ import annotations

import json
import time
import unittest

import test_orca_plugin_refresh as base
from test_orca_plugin_refresh import FakeOrca, refresh, terminal

import refresh_feed
import refresh_resume

HANDLE = "term_demo-a"
ONE = "suggestion one"
TWO = "suggestion two"
BOX = "fix the box"
LIMIT = 0.3


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


class LoggedOrca(FakeOrca):
    """A fake Orca that flags every backspace not preceded by a probe character that the draft showed exactly."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.before = None
        self.after = None
        self.stray_backspaces: list[object] = []
        self.backspaces = 0

    def shows_probe(self) -> bool:
        shown, before = self.after, self.before
        if shown is None or before is None:
            return False
        if shown == refresh.PROBE_KEY:
            return True
        return any(shown == before[:index] + refresh.PROBE_KEY + before[index:] for index in range(len(before) + 1))

    def keys(self, handle, text):
        if text == refresh.BACKSPACE:
            self.backspaces += 1
            if not (self.shows_probe() and self.draft(handle) == self.after):
                self.stray_backspaces.append(self.draft(handle))
            self.after = None
        else:
            self.before = self.draft(handle) or ""
        super().keys(handle, text)
        if text != refresh.BACKSPACE:
            self.after = self.draft(handle)


class ProbeInterruptedTest(unittest.TestCase):
    drive_setup = base.DriveTest.setUp
    write_marker = base.DriveTest.write_marker
    simulate = base.DriveTest.simulate

    def setUp(self):
        self.drive_setup()
        self.live = {HANDLE: terminal(HANDLE, "claude")}

    def fake(self, **kwargs):
        fake = LoggedOrca([terminal(HANDLE, "claude")], on_send=self.simulate, **kwargs)
        self.addCleanup(lambda: self.assertEqual([], fake.stray_backspaces))
        return fake

    def session(self, fake):
        return refresh.plan_sessions(fake, self.state, "never", [])[0]

    def pump(self, fake, entry, steps, restore=None):
        for _ in range(steps):
            if entry["status"] != "pending":
                break
            refresh.step(fake, entry, self.state["hosts"]["claude"], self.live)
            if restore:
                restore()

    def probes(self, fake):
        return [text for _, text in fake.keystrokes].count(refresh.PROBE_KEY)

    def handed_over(self, entry):
        item = refresh.follow_item(entry, "never", time.time())
        return refresh_feed.RunFeed("a" * 32, LIMIT, LIMIT).fresh({"follow_up": [json.loads(json.dumps(item))]})[0], item

    def follow(self, fake, entry, restore=None):
        def sleep(seconds):
            if restore:
                restore()
            time.sleep(0.02)
        refresh.follow_up(fake, [entry], self.state, sleep=sleep)

    def test_초안이_다른_추천으로_바뀌어도_확인_글자가_없으면_기다렸다가_안정되면_다시_확인해_보낸다(self):
        """확인 뒤 추천 문구가 글자 없이 바뀌면 실패로 두지 않고 대기로 남기며, 새 문구가 안정되면 다음 확인이 끝나 명령을 보내고 done으로 끝난다."""
        # Given
        fake = self.fake(ghosts={HANDLE: ONE})
        replaced = []

        def replace_suggestion(fake, handle, text):
            if text == refresh.PROBE_KEY and not replaced:
                replaced.append(text)
                fake.typed[handle] = ""
                fake.ghosts[handle] = TWO
        fake.on_keys = replace_suggestion
        entry = self.session(fake)

        # When
        self.pump(fake, entry, 2)
        waiting = (entry["status"], entry["detail"], self.probes(fake), list(fake.sent))
        self.pump(fake, entry, 1)
        still_waiting = (entry["status"], entry["detail"], self.probes(fake))
        refresh.drive(fake, [entry], self.state, time.time() + 5, sleep=lambda seconds: None)

        # Then
        self.assertEqual(("pending", "probe_kept_interrupted", 1, []), waiting)
        self.assertEqual(("pending", "probe_kept_interrupted", 1), still_waiting)
        self.assertEqual(2, self.probes(fake))
        self.assertEqual(1, fake.backspaces)
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)
        self.assertEqual("done", entry["status"])

    def test_확인이_다섯_번_끊겨도_세션은_대기로_남고_여섯_번째_확인이_끝나면_보낸다(self):
        """확인이 연달아 다섯 번 끊기고 매번 초안이 원래대로 돌아와도 네 번째와 다섯 번째 뒤에 대기이고, 여섯 번째 확인이 끝나면 명령을 보내 done으로 끝난다."""
        # Given
        fake = self.fake(ghosts={HANDLE: ONE})

        def interrupt(fake, handle, text):
            if text == refresh.PROBE_KEY and self.probes(fake) <= 5:
                fake.typed[handle] = ""
                fake.ghosts.pop(handle, None)
        fake.on_keys = interrupt
        entry = self.session(fake)
        waiting: dict[int, tuple[str, str]] = {}

        def record():
            waiting.setdefault(self.probes(fake), (entry["status"], entry["detail"]))
            fake.ghosts.setdefault(HANDLE, ONE)

        # When
        self.pump(fake, entry, 40, restore=record)
        refresh.drive(fake, [entry], self.state, time.time() + 5, sleep=lambda seconds: None)

        # Then
        self.assertEqual(("pending", "probe_kept_interrupted"), waiting[4])
        self.assertEqual(("pending", "probe_kept_interrupted"), waiting[5])
        self.assertEqual(6, self.probes(fake))
        self.assertEqual(1, fake.backspaces)
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)
        self.assertEqual("done", entry["status"])

    def test_확인_글자가_세_번째_자리에_남으면_바로_실패로_끝내고_더_입력하지_않는다(self):
        """확인 글자가 3번째 자리에 남으면 probe_character_left로 바로 실패하고, 이후 어떤 키도 그 세션에 가지 않는다."""
        # Given
        fake = self.fake(typed={HANDLE: "ab"})
        fake.on_keys = lambda fake, handle, text: fake.typed.__setitem__(handle, fake.typed[handle] + "U")
        entry = self.session(fake)

        # When
        self.pump(fake, entry, 2)
        failed = (entry["status"], entry["detail"], entry["probe_position"])
        refresh.drive(fake, [entry], self.state, time.time() + 0.2, sleep=lambda seconds: None)
        self.pump(fake, entry, 5)

        # Then
        self.assertEqual(("failed", "probe_character_left", 3), failed)
        self.assertEqual([(HANDLE, refresh.PROBE_KEY)], fake.keystrokes)
        self.assertEqual("abxU", fake.draft(HANDLE))
        self.assertEqual([], fake.sent)

    def changed_line(self):
        fake = self.fake(ghosts={HANDLE: ONE})

        def change(fake, handle, text):
            if text == refresh.PROBE_KEY and not fake.__dict__.get("changed"):
                fake.changed = True
                fake.typed[handle] = BOX
        fake.on_keys = change
        return fake

    def test_확인_뒤_초안이_다른_글로_바뀌어_위치를_모르면_입력하지_않고_기다리다_비면_다시_확인한다(self):
        """위치를 알 수 없는 변경된 초안이 남아 있는 동안 키를 보내지 않고, 초안이 비어 추천이 돌아오면 다음 확인이 돌아 명령을 보낸다."""
        # Given
        fake = self.changed_line()
        entry = self.session(fake)

        # When
        self.pump(fake, entry, 2)
        keys_after_probe = list(fake.keystrokes)
        self.pump(fake, entry, 10)
        waiting = (entry["status"], entry["detail"], "probe_position" in entry, list(fake.keystrokes) == keys_after_probe)
        fake.typed[HANDLE] = ""
        self.pump(fake, entry, 1)
        cleared = (entry["status"], entry["detail"], list(fake.keystrokes) == keys_after_probe)
        refresh.drive(fake, [entry], self.state, time.time() + 5, sleep=lambda seconds: None)

        # Then
        self.assertEqual(("pending", "probe_interrupted_check_input", False, True), waiting)
        self.assertEqual(("pending", "probe_kept_interrupted", True), cleared)
        self.assertEqual(2, self.probes(fake))
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)
        self.assertEqual("done", entry["status"])

    def test_초안이_다른_글인_채_도우미의_한도에_닿으면_probe_interrupted_check_input으로_실패한다(self):
        """판단할 수 없는 초안이 남은 채 도우미의 한도에 닿으면 어떤 키도 더 보내지 않고 probe_interrupted_check_input으로 실패하며, 넘긴 항목에는 초안 글이 들어 있지 않다."""
        # Given
        fake = self.changed_line()
        entry = self.session(fake)
        self.pump(fake, entry, 2)
        entry["status"] = "deferred"
        handoff, item = self.handed_over(entry)
        keys = list(fake.keystrokes)

        # When
        self.follow(fake, handoff)

        # Then
        self.assertEqual(("failed", "probe_interrupted_check_input"), (handoff["status"], handoff["detail"]))
        self.assertEqual(keys, fake.keystrokes)
        self.assertEqual([], fake.sent)
        self.assertNotIn(BOX, json.dumps(item))
        self.assertNotIn(ONE, json.dumps(item))

    def test_모든_확인이_끊긴_채_도우미의_한도에_닿으면_probe_kept_interrupted로_건너뛴다(self):
        """확인이 매번 끊기고 입력줄이 깨끗한 채 도우미의 한도에 닿으면 skipped와 probe_kept_interrupted로 끝나며, 도우미가 확인을 계속 시도한다."""
        # Given
        fake = self.fake(ghosts={HANDLE: ONE})

        def interrupt(fake, handle, text):
            if text == refresh.PROBE_KEY:
                fake.typed[handle] = ""
                fake.ghosts.pop(handle, None)
        fake.on_keys = interrupt
        entry = self.session(fake)
        restore = lambda: fake.ghosts.setdefault(HANDLE, ONE)
        refresh.drive(fake, [entry], self.state, time.time() + LIMIT, sleep=lambda seconds: (restore(), time.sleep(0.02)), expire="deferred")
        handoff, _ = self.handed_over(entry)
        before = self.probes(fake)

        # When
        self.follow(fake, handoff, restore)

        # Then
        self.assertEqual("deferred", entry["status"])
        self.assertEqual(("skipped", "probe_kept_interrupted"), (handoff["status"], handoff["detail"]))
        self.assertGreater(self.probes(fake), before)
        self.assertEqual([], fake.sent)

    def test_넘겨받은_도우미가_깨끗한_줄을_다시_읽어_확인에_성공하면_보낸다(self):
        """판단할 수 없던 초안이 비고 추천이 돌아와 깨끗해지면 도우미가 그 세션에서 다시 확인해 명령을 보내고 done으로 끝낸다."""
        # Given
        fake = self.changed_line()
        entry = self.session(fake)
        self.pump(fake, entry, 2)
        entry["status"] = "deferred"
        handoff, _ = self.handed_over(entry)
        handoff["deadline"] = time.time() + 5

        def clear():
            fake.typed[HANDLE] = ""

        # When
        self.follow(fake, handoff, clear)

        # Then
        self.assertEqual("done", handoff["status"])
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)

    def test_넘기는_세션이_대기_이유로_이어서_기다릴_수_있다(self):
        """다시 확인을 기다리는 두 이유는 이어하기에서도 기다림으로 취급한다."""
        # Given

        # When
        waiting = refresh_resume.WAITING_REASONS

        # Then
        self.assertTrue({"probe_kept_interrupted", "probe_interrupted_check_input"} <= waiting)


if __name__ == "__main__":
    unittest.main()
