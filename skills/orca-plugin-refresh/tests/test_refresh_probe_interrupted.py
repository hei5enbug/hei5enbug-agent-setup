from __future__ import annotations

import json
import time
import unittest
from pathlib import Path

import test_orca_plugin_refresh as base
from test_orca_plugin_refresh import FakeOrca, refresh, terminal

import refresh_feed
import refresh_follow
import refresh_probe
import refresh_resume
import refresh_sessions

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


class ScreenReadOrca(FakeOrca):
    screen = refresh.Orca.screen
    draft = refresh.Orca.draft
    unreadable = None
    fail_after_probe = False
    fail_next_read = False

    def keys(self, handle, text):
        super().keys(handle, text)
        if self.fail_after_probe and text == "x":
            self.fail_after_probe = False
            self.fail_next_read = True

    def call(self, *args, **kwargs):
        command, action, flag, handle, option, *_ = args
        assert (command, action, flag) == ("terminal", "read", "--terminal")
        terminal = {"tail": list(self.screens.get(handle, base.CLAUDE_EMPTY))}
        if self.unreadable == "error" or self.fail_next_read:
            self.fail_next_read = False
            raise refresh.RefreshError("orca_invalid", "screen unreadable")
        if option == "--screen" and self.unreadable != "missing":
            terminal["draft"] = self.typed.get(handle) or self.ghosts.get(handle, "")
        return {"terminal": terminal}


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

    def test_화면_읽기에만_초안이_있어도_확인_글자를_지우고_다시_불러온다(self):
        """Orca가 화면 읽기에만 초안을 담아도 확인 글자를 한 번 쓰고 지운 뒤 플러그인을 다시 불러온다."""
        # Given
        fake = ScreenReadOrca([terminal(HANDLE, "claude")], ghosts={HANDLE: "demo suggestion"}, on_send=self.simulate)
        entry = self.session(fake)
        clock = base.SimulatedClock(self, refresh_sessions, refresh_probe)

        # When
        with base.patch.object(refresh_sessions, "POLL_SECONDS", 2):
            refresh.drive(fake, [entry], self.state, clock.time() + 20, sleep=clock.sleep)

        # Then
        self.assertEqual([(HANDLE, "x"), (HANDLE, "\x7f")], fake.keystrokes)
        self.assertEqual("demo suggestion", fake.screen(HANDLE)[1])
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)
        self.assertEqual("done", entry["status"])

    def test_입력줄을_열_번_읽지_못하면_아무것도_입력하지_않고_기다린다(self):
        """화면 읽기가 실패하거나 초안 항목이 없으면 열 번 확인해도 명령이나 확인 글자를 입력하지 않는다."""
        for failure in ("error", "missing"):
            with self.subTest(failure=failure):
                # Given
                fake = ScreenReadOrca([terminal(HANDLE, "claude")], ghosts={HANDLE: "demo suggestion"})
                fake.unreadable = failure
                entry = self.session(fake)

                # When
                self.pump(fake, entry, 10)

                # Then
                self.assertEqual(("pending", "input_line_unreadable"), (entry["status"], entry["detail"]))
                self.assertEqual([], fake.keystrokes)
                self.assertEqual([], fake.sent)

    def test_새_apply가_혼자_남은_확인_글자를_하나_지우고_명령을_보낸다(self):
        """확인 글자를 쓴 직후 읽기가 실패해도, 새 apply에서 그 글자 하나만 지우고 명령을 보낸다."""
        # Given
        self.write_marker(HANDLE, "claude", transcript=Path(self.temp.name) / "demo-original.jsonl")
        fake = ScreenReadOrca([terminal(HANDLE, "claude")], ghosts={HANDLE: "demo suggestion"}, on_send=self.simulate)
        fake.fail_after_probe = True
        original = self.session(fake)
        self.pump(fake, original, 2)
        restarted = self.session(fake)
        clock = base.SimulatedClock(self, refresh_sessions, refresh_probe)

        # When
        with base.patch.object(refresh_sessions, "POLL_SECONDS", 2):
            refresh.drive(fake, [restarted], self.state, clock.time() + 20, sleep=clock.sleep)

        # Then
        self.assertEqual(("pending", "probe_interrupted_check_input"), (original["status"], original["detail"]))
        self.assertEqual([(HANDLE, "x"), (HANDLE, "\x7f")], fake.keystrokes)
        self.assertEqual("demo suggestion", fake.screen(HANDLE)[1])
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)
        self.assertEqual("done", restarted["status"])

    def test_대화가_바뀌면_앞선_확인의_기록으로_새_대화의_글자를_지우지_않는다(self):
        """같은 터미널에서 다른 대화가 시작되면 앞선 확인 기록을 버리고 새 대화에 사용자가 쓴 글자는 그대로 둔다."""
        # Given
        self.write_marker(HANDLE, "claude", transcript=Path(self.temp.name) / "demo-original.jsonl")
        fake = ScreenReadOrca([terminal(HANDLE, "claude")], ghosts={HANDLE: ONE})
        fake.fail_after_probe = True
        self.pump(fake, self.session(fake), 2)
        self.write_marker(HANDLE, "claude", transcript=Path(self.temp.name) / "demo-replacement.jsonl")
        fake.typed[HANDLE] = "x"
        entry = self.session(fake)

        # When
        self.pump(fake, entry, 1)

        # Then
        self.assertEqual("x", fake.draft(HANDLE))
        self.assertEqual([(HANDLE, "x")], fake.keystrokes)
        self.assertEqual([], fake.sent)
        self.assertFalse(refresh_probe.has_pending_probe(entry))

    def test_보내지_못한_확인_글자의_기록으로_사용자가_쓴_글자를_지우지_않는다(self):
        """확인 키가 거부되거나 전송 전에 막히면 그 뒤에 사용자가 쓴 글자를 지우지 않는다."""
        # Given
        self.write_marker(HANDLE, "claude", transcript=Path(self.temp.name) / "demo-original.jsonl")
        for code in ("input_not_accepted", "already_running", "session_claimed", "command_failed"):
            with self.subTest(code=code):
                fake = ScreenReadOrca([terminal(HANDLE, "claude")], ghosts={HANDLE: ONE})
                error = refresh.RefreshError(code, "Probe was not sent.")
                if code == "command_failed":
                    error.__cause__ = OSError("Could not start Orca.")
                with base.patch.object(fake, "keys", side_effect=error):
                    self.pump(fake, self.session(fake), 2)
                fake.typed[HANDLE] = "x"
                entry = self.session(fake)

                # When
                self.pump(fake, entry, 1)

                # Then
                self.assertEqual("x", fake.draft(HANDLE))
                self.assertEqual([], fake.keystrokes)
                self.assertFalse(refresh_probe.has_pending_probe(entry))

    def test_대화의_신원을_확인하지_못하면_확인_글자를_지우지_않는다(self):
        """확인 키는 보내졌지만 대화의 신원을 모르면 초안이 그 글자 하나인 경우에도 그대로 둔다."""
        # Given
        fake = ScreenReadOrca([terminal(HANDLE, "claude")], ghosts={HANDLE: ONE})
        fake.fail_after_probe = True
        self.pump(fake, self.session(fake), 2)
        entry = self.session(fake)

        # When
        self.pump(fake, entry, 1)

        # Then
        self.assertEqual("x", fake.draft(HANDLE))
        self.assertEqual([(HANDLE, "x")], fake.keystrokes)
        self.assertEqual(("pending", "probe_interrupted_check_input"), (entry["status"], entry["detail"]))

    def test_초안을_세_분_넘게_읽지_못해도_기한_안에_다시_읽으면_복원한다(self):
        """지운 초안을 복원하기 전에 화면 읽기가 세 분 넘게 실패해도 글을 메모리에 두고 기한 안에 읽기가 돌아오면 복원한다."""
        # Given
        clock = base.SimulatedClock(self, refresh_follow, refresh_sessions, refresh_probe)
        start = clock.time()

        def after_send(fake, handle, command):
            self.simulate(fake, handle, command)
            fake.unreadable = "missing"

        fake = ScreenReadOrca([terminal(HANDLE, "claude")], typed={HANDLE: "demo draft"}, on_send=after_send)
        entry = self.session(fake)
        entry["deadline"] = start + 240
        waiting = []

        def sleep(seconds):
            clock.sleep(2)
            if clock.time() - start == 190:
                waiting.append((entry["status"], list(fake.keystrokes)))
                fake.unreadable = None

        # When
        refresh.follow_up(fake, [entry], self.state, sleep=sleep)

        # Then
        self.assertEqual([("restoring", fake.keystrokes[:-1])], waiting)
        self.assertEqual([(HANDLE, "/reload-plugins")], fake.sent)
        self.assertEqual("demo draft", fake.draft(HANDLE))
        self.assertEqual(("done", "restored"), (entry["status"], entry["input"]))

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

    def test_사용자_글은_그대로_두고_확인_글자만_남으면_지운다(self):
        """초안과 확인 글자가 함께 있으면 기한까지 그대로 두고, 확인 글자만 남으면 지운다."""
        recovered, blocked = HANDLE, "term_demo-b"
        # Given
        fake = ScreenReadOrca([terminal(handle, "claude") for handle in (recovered, blocked)], on_send=self.simulate)
        for handle in (recovered, blocked):
            self.write_marker(handle, "claude", transcript=Path(self.temp.name) / f"{handle}.jsonl")
        entries = refresh.plan_sessions(fake, self.state, "never", [])
        live = {item["handle"]: item for item in fake.terminals()}
        for entry in entries:
            fake.typed[entry["handle"]] = "demo text"
            refresh.step(fake, entry, self.state["hosts"]["claude"], live)
            fake.fail_after_probe = True
            refresh.step(fake, entry, self.state["hosts"]["claude"], live)
        clock = base.SimulatedClock(self, refresh_feed, refresh_follow, refresh_sessions, refresh_probe)
        handed = clock.time()
        items = [refresh.follow_item(entry, "never", handed) for entry in entries]
        entries = refresh_feed.RunFeed("a" * 32, refresh.FOLLOW_UP_SECONDS, refresh.SELF_WAIT_SECONDS).fresh({"follow_up": items})
        blocked_at = []

        def sleep(seconds):
            if fake.typed[recovered] == "demo textx":
                blocked_at.append(list(fake.keystrokes))
                fake.typed[recovered] = "x"
            clock.sleep(3600 if entries[0]["status"] == "done" else 2)

        # When
        refresh.follow_up(fake, entries, self.state, sleep=sleep)

        # Then
        self.assertEqual([[(recovered, "x"), (blocked, "x")]], blocked_at)
        self.assertEqual([(recovered, "x"), (blocked, "x"), (recovered, "\x7f")], fake.keystrokes)
        self.assertEqual("demo textx", fake.typed[blocked])
        self.assertEqual([(recovered, "/reload-plugins")], fake.sent)
        self.assertEqual("done", entries[0]["status"])
        self.assertEqual(("failed", "probe_character_left", 10),
                         (entries[1]["status"], entries[1]["detail"], entries[1]["probe_position"]))
        self.assertEqual(blocked, refresh.public(entries[1])["terminal_handle"])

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

    def test_보고_안내는_도우미의_여섯_시간_한도와_확인_글자_처리를_알린다(self):
        """보고 안내와 참조 문서는 여섯 시간 한도와 스크립트의 확인 글자 처리를 설명한다."""
        # Given
        skill = Path(__file__).resolve().parents[1]
        paths = ["SKILL.md", "references/safety-and-limits.md", "references/busy-sessions.md",
                 "references/manual-finish.md", "references/resume.md"]

        # When
        texts = [(skill / path).read_text(encoding="utf-8").lower() for path in paths]

        # Then
        for path, text in zip(paths, texts):
            with self.subTest(path=path):
                self.assertRegex(text, r"six[- ]hours?")
                self.assertNotRegex(text, r"\b(?:one|an)[- ]hour\b")
                self.assertNotIn("stray `x`", text)
        self.assertIn("unfinished script work", " ".join(texts[0].split()))
        self.assertIn("leave probe cleanup to `apply`", texts[3])


if __name__ == "__main__":
    unittest.main()
