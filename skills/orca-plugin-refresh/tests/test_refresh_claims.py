from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_orca_plugin_refresh as base
from test_orca_plugin_refresh import FINISHED_TURN, RUNNING_TURN, FakeOrca, refresh, terminal, turn_end, write_records

import refresh_claims
import refresh_core
import refresh_decide
import refresh_feed
import refresh_follow
import refresh_install
import refresh_interrupt
import refresh_sessions
from refresh_orca import Orca

REAL_ALIVE = refresh_claims.alive
REAL_STARTED = refresh_claims.process_started_at


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


RUN_ID = "a" * 32
OTHER_RUN_ID = "b" * 32
A, B = "term_demo-a", "term_demo-b"
WAIT_LIMIT = 15.0
RELOADED = {"type": "system", "subtype": "local_command", "content": "<local-command-stdout>Reloaded: 7 plugins</local-command-stdout>"}
PROCESSES = {"foreground": {"pid": 9001, "started": 101.0}, "helper": {"pid": 9002, "started": 102.0},
             "other": {"pid": 9003, "started": 103.0}, "second_helper": {"pid": 9004, "started": 104.0}}


def wait_until(check, limit=WAIT_LIMIT):
    deadline = time.time() + limit
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return False


def sessions_lock_held() -> bool:
    try:
        with refresh_core.exclusive("sessions"):
            return False
    except refresh_core.RefreshError as error:
        return error.code == "already_running"


class GuardedOrca(Orca):
    """The real Orca write boundary on top of a fake terminal: every key and command takes the typing lock and passes the
    claim check, and each is recorded with the process that typed it and whether the lock was held."""

    def __init__(self, fake, who, slow=0.0):
        self.command = ["orca"]
        self.fake, self.who, self.slow = fake, who, slow
        self.typed: list[tuple[str, str, str]] = []
        self.unlocked: list[tuple[str, str]] = []
        self.active = 0
        self.most_active = 0
        self.guard = threading.Lock()

    def call(self, *args, timeout=30.0):
        if args[:2] != ("terminal", "send"):
            raise AssertionError(args)
        handle, text = args[args.index("--terminal") + 1], args[args.index("--text") + 1]
        enter = "--enter" in args
        self.typed.append((handle, text, self.who()))
        if not sessions_lock_held():
            self.unlocked.append((handle, text))
        with self.guard:
            self.active += 1
            self.most_active = max(self.most_active, self.active)
        try:
            time.sleep(self.slow)
            (self.fake.send if enter else self.fake.keys)(handle, text)
        finally:
            with self.guard:
                self.active -= 1
        return {"send": {"accepted": True}}

    def terminals(self):
        return self.fake.terminals()

    def screen(self, handle):
        return self.fake.screen(handle)

    def draft(self, handle):
        return self.fake.draft(handle)

    def idle(self, handle):
        return self.fake.idle(handle)

    def wait_idle(self, handle, timeout_ms, track=None):
        return self.fake.wait_idle(handle, timeout_ms, track)

    def mail_pending(self, handle):
        return self.fake.mail_pending(handle)

    def sent_to(self, handle):
        return [text for target, text in self.fake.sent if target == handle]

    def keys_to(self, handle):
        return [text for target, text in self.fake.keystrokes if target == handle]


class HookedOrca(FakeOrca):
    """A fake terminal that runs one callback the first time the draft is read while its condition holds, which is how a
    test lets another process act in the middle of a sequence without holding the typing lock."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hooks: list[list] = []

    def when(self, condition, action):
        self.hooks.append([condition, action, False])

    def draft(self, handle):
        for hook in self.hooks:
            if not hook[2] and hook[0](self):
                hook[2] = True
                hook[1]()
        return super().draft(handle)


class ClaimCase(unittest.TestCase):
    drive_setup = base.DriveTest.setUp
    write_marker = base.DriveTest.write_marker
    simulate = base.DriveTest.simulate

    def setUp(self):
        self.drive_setup()
        self.here = threading.local()
        self.live = set(PROCESSES)
        for target, replacement in (
                ("me", lambda: dict(PROCESSES[self.name()])),
                ("alive", lambda record: any(record.get("pid") == PROCESSES[name]["pid"] for name in self.live)),
                ("process_started_at", lambda pid: next((item["started"] for item in PROCESSES.values() if item["pid"] == pid), None))):
            patcher = patch.object(refresh_claims, target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.threads: list[threading.Thread] = []
        self.failures: list[BaseException] = []
        self.addCleanup(self.join_helpers)

    def name(self):
        return getattr(self.here, "name", "foreground")

    @contextlib.contextmanager
    def acting(self, name):
        before = self.name()
        self.here.name = name
        try:
            yield
        finally:
            self.here.name = before

    def guarded(self, fake, slow=0.0):
        return GuardedOrca(fake, self.name, slow)

    def join_helpers(self):
        for thread in self.threads:
            thread.join(timeout=WAIT_LIMIT)

    def save_run(self, run_id=RUN_ID, **extra):
        refresh.save_json(refresh.run_path(run_id), {**self.state, "run_id": run_id, **extra})

    def session(self, handle, records, host="claude"):
        path = write_records(Path(self.temp.name) / f"{handle}.jsonl", records)
        self.write_marker(handle, host, transcript=path)
        return path

    def queued_item(self, handle, path, **extra):
        return {"handle": handle, "host": "claude", "actions": ["reload"], "queued": ["reload"], "queued_at": time.time(),
                "queue_transcript": str(path), "queue_offset": path.stat().st_size, "detail": "commands_queued", "deferred_at": time.time(), **extra}

    def helper_state(self, item, **extra):
        status = {"status": "deferred", "terminal": f"…{item['handle'][-6:]}"}
        self.save_run(follow_up=[item], sessions={item["handle"]: status}, helper={"pid": os.getpid(), "started_at": refresh.now()}, **extra)

    def start_helper(self, orca, run_id=RUN_ID, name="helper"):
        def work():
            self.here.name = name
            try:
                with patch.object(refresh, "Orca", return_value=orca):
                    refresh.command_self_apply(run_id, sleep=lambda seconds: time.sleep(0.01))
            except BaseException as error:
                self.failures.append(error)

        thread = threading.Thread(target=work, daemon=True)
        self.threads.append(thread)
        thread.start()
        return thread

    def claimed_by_helper(self, handle):
        with self.acting("foreground"):
            return refresh_claims.holder(handle) is not None


class SessionsLockTest(ClaimCase):
    def test_도우미가_보낸_명령의_결과를_기다리는_동안에는_다른_프로세스가_sessions_잠금을_얻는다(self):
        """term_demo-a에 /compact를 보낸 뒤 기록에 결과가 아직 없는 동안에도 다른 프로세스가 already_running 없이 sessions 잠금에 들어간다."""
        # Given
        self.session(A, FINISHED_TURN)
        self.write_marker(A, "claude", digest="old", transcript=Path(self.temp.name) / f"{A}.jsonl")
        fake = self.guarded(FakeOrca([terminal(A, "claude")]))
        self.save_run(follow_up=[{"handle": A, "host": "claude", "actions": ["compact"], "detail": "busy", "deferred_at": time.time()}])
        self.start_helper(fake)
        self.assertTrue(wait_until(lambda: (A, "/compact") in fake.fake.sent))

        # When
        held = sessions_lock_held()

        # Then
        self.assertFalse(held)
        self.assertEqual([], fake.unlocked)
        self.write_marker(A, "claude")
        self.assertTrue(wait_until(lambda: refresh.load_run(RUN_ID)["sessions"].get(A, {}).get("status") == "done"))

    def test_잠금을_3초_쥐면_기다리던_apply가_진행하고_40초_쥐면_already_running을_낸다(self):
        """잠금을 3초 동안 쥐고 있으면 기다리는 apply가 이어서 세션에 보내고, 40초 동안 쥐고 있으면 아무것도 보내지 않고 already_running을 낸다."""
        # Given
        self.save_run()

        def apply_while_held(seconds):
            clock = SimpleNamespace(now=1000.0)
            holder = refresh_core.exclusive("sessions")
            holder.__enter__()
            released = []

            def sleep(step):
                clock.now += step
                if clock.now >= 1000.0 + seconds and not released:
                    released.append(True)
                    holder.__exit__(None, None, None)

            fake = self.guarded(FakeOrca([terminal(A, "claude")], on_send=self.simulate))
            try:
                with patch.object(refresh_core, "time", SimpleNamespace(time=lambda: clock.now, sleep=sleep)), patch.object(refresh, "Orca", return_value=fake):
                    try:
                        return fake, refresh.command_apply(RUN_ID, "never", [A], 5, spawn=lambda run: 1, sleep=lambda step: None), None
                    except refresh_core.RefreshError as error:
                        return fake, None, error.code
            finally:
                if not released:
                    holder.__exit__(None, None, None)

        # When
        short, short_result, short_error = apply_while_held(3)
        long, long_result, long_error = apply_while_held(40)

        # Then
        self.assertEqual((None, "done"), (short_error, short_result["sessions"][0]["status"]))
        self.assertEqual([(A, "/reload-plugins")], [(handle, text) for handle, text, _ in short.typed])
        self.assertEqual(("already_running", None), (long_error, long_result))
        self.assertEqual([], long.typed)

    def test_도우미와_apply가_함께_돌아도_보내는_순간만_잠그고_두_전송은_겹치지_않는다(self):
        """도우미가 term_demo-b를 확인하는 동안 apply가 term_demo-a에 보내도 모든 전송은 잠금을 쥔 채 일어나고 두 전송이 겹치지 않는다."""
        # Given
        self.write_marker("term_demo-c", "codex")
        busy = self.session(B, RUNNING_TURN)
        fake = self.guarded(FakeOrca([terminal(B, "claude"), terminal(A, "claude")], on_send=self.simulate), slow=0.03)
        self.save_run(follow_up=[self.queued_item(B, busy, detail="busy", queued=[])], helper={"pid": os.getpid(), "started_at": refresh.now()})
        self.start_helper(fake)

        # When
        with patch.object(refresh, "Orca", return_value=fake):
            result = refresh.command_apply(RUN_ID, "never", [A], 5, spawn=lambda run: 1)
        fake.fake.list = [item for item in fake.fake.list if item["handle"] != B]
        self.join_helpers()

        # Then
        self.assertEqual("done", result["sessions"][0]["status"])
        self.assertEqual([], self.failures)
        self.assertEqual([], fake.unlocked)
        self.assertEqual(1, fake.most_active)


class ClaimsRecordTest(ClaimCase):
    def test_점유_기록은_잠금_파일_옆_한_파일에_세션과_실행_프로세스를_담고_끝난_프로세스의_점유는_세지_않는다(self):
        """점유는 sessions.lock 옆 claims.json에 세션별로 실행 ID와 프로세스 정보와 함께 남고, 프로세스가 끝나면 다른 프로세스가 그 세션을 점유할 수 있다."""
        # Given
        refresh_claims.use_run(RUN_ID)
        with self.acting("helper"):
            refresh_claims.take(A)

        # When
        record = json.loads((refresh_core.state_root() / "claims.json").read_text())[A]
        with self.acting("foreground"):
            blocked = refresh_claims.take(A)
        self.live.discard("helper")
        with self.acting("foreground"):
            taken = refresh_claims.take(A)

        # Then
        self.assertTrue((refresh_core.state_root() / "sessions.lock").parent == (refresh_core.state_root() / "claims.json").parent)
        self.assertEqual({"pid": 9002, "started": 102.0, "run_id": RUN_ID}, record)
        self.assertFalse(blocked)
        self.assertTrue(taken)

    def test_프로세스_번호가_다른_프로세스에게_재사용되면_그_점유는_세지_않는다(self):
        """같은 pid가 다른 시작 시각을 가진 새 프로세스를 가리키면 옛 점유는 살아 있는 점유로 세지 않는다."""
        # Given
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(child.kill)
        started = REAL_STARTED(child.pid)

        # When
        with patch.object(refresh_claims, "process_started_at", REAL_STARTED):
            running = REAL_ALIVE({"pid": child.pid, "started": started})
            reused = REAL_ALIVE({"pid": child.pid, "started": started + 3600})

        # Then
        self.assertTrue(running)
        self.assertFalse(reused)


class HandoffTest(ClaimCase):
    def holding_helper(self, records=FINISHED_TURN):
        """A helper that confirms a queued reload in term_demo-a and so keeps it claimed."""
        path = self.session(A, records)
        fake = HookedOrca([terminal(A, "claude"), terminal(B, "claude")], on_send=self.simulate)
        orca = self.guarded(fake)
        self.save_run(follow_up=[self.queued_item(A, path)], sessions={A: {"status": "deferred", "terminal": "…demo-a"}},
                      helper={"pid": os.getpid(), "started_at": refresh.now()})
        self.start_helper(orca)
        self.assertTrue(wait_until(lambda: self.claimed_by_helper(A)))
        return path, fake, orca

    def end_helper(self, fake):
        fake.list = [item for item in fake.list if item["handle"] != A]
        self.join_helpers()

    def test_도우미가_확인하는_세션에_같은_실행의_두번째_apply는_키를_보내지_않고_도우미가_항목을_지킨다(self):
        """도우미가 term_demo-a의 대기열 명령을 확인하는 동안 같은 실행의 apply가 --terminal term_demo-a로 돌아도 아무 키도 보내지 않고 항목은 도우미에 남는다."""
        # Given
        path, fake, orca = self.holding_helper()

        # When
        with patch.object(refresh, "Orca", return_value=orca):
            result = refresh.command_apply(RUN_ID, "never", [A], 5, spawn=lambda run: 1)

        # Then
        self.assertEqual([], orca.typed)
        self.assertEqual(("deferred", "already_handled_in_this_run"), (result["sessions"][0]["status"], result["sessions"][0]["detail"]))
        self.assertTrue(self.claimed_by_helper(A))
        self.assertEqual([A], [item["handle"] for item in refresh.load_run(RUN_ID)["follow_up"]])
        self.end_helper(fake)

    def test_새_실행의_apply는_점유된_세션을_자기_도우미에_넘기고_그_도우미는_점유가_끝난_뒤에야_보낸다(self):
        """다른 실행의 도우미가 term_demo-a를 점유한 동안 새 refresh의 apply는 키를 보내지 않고 자기 도우미에 넘기며, 그 도우미도 점유 프로세스가 끝나기 전에는 보내지 않는다."""
        # Given
        path, fake, orca = self.holding_helper()
        self.save_run(OTHER_RUN_ID)
        spawned = []

        # When
        with patch.object(refresh, "Orca", return_value=orca):
            result = refresh.command_apply(OTHER_RUN_ID, "never", [A], 1, spawn=lambda run: spawned.append(run) or 1, sleep=lambda seconds: time.sleep(0.01))
        entries = refresh_feed.RunFeed(OTHER_RUN_ID, 3600, 3600).poll()
        details, sent_before_end = [], []

        def observe(seconds):
            details.append(entries[0]["detail"])
            if len(details) == 5:
                sent_before_end.extend(orca.typed)
                self.live.discard("helper")
            if len(details) > 400:
                raise AssertionError("the second helper never finished")
            time.sleep(0.01)

        with self.acting("second_helper"):
            refresh_follow.follow_up(orca, entries, refresh.load_run(OTHER_RUN_ID), sleep=observe)

        # Then
        self.assertEqual(("deferred", [OTHER_RUN_ID]), (result["sessions"][0]["status"], spawned))
        self.assertEqual([], sent_before_end)
        self.assertIn("session_claimed", details)
        self.assertEqual([(A, "/reload-plugins", "second_helper")], orca.typed)
        self.end_helper(fake)

    def test_점유되지_않은_다른_세션에는_도우미가_다른_세션을_확인하는_동안에도_apply가_명령을_보낸다(self):
        """도우미가 term_demo-a를 확인하는 동안 다른 프로세스의 apply --terminal term_demo-b는 놀고 있는 그 세션에 명령을 보내 끝내고 term_demo-a에는 보내지 않는다."""
        # Given
        path, fake, orca = self.holding_helper()

        # When
        with patch.object(refresh, "Orca", return_value=orca):
            result = refresh.command_apply(RUN_ID, "never", [B], 5, spawn=lambda run: 1)

        # Then
        self.assertEqual("done", result["sessions"][0]["status"])
        self.assertEqual([(B, "/reload-plugins", "foreground")], orca.typed)
        self.assertEqual([], orca.unlocked)
        self.assertTrue(self.claimed_by_helper(A))
        self.end_helper(fake)


class SequenceTest(ClaimCase):
    def probing_session(self):
        fake = HookedOrca([terminal(A, "claude"), terminal(B, "claude")], ghosts={A: "추천 문구"}, on_send=self.simulate)
        orca = self.guarded(fake)
        live = {A: terminal(A, "claude")}
        return fake, orca, live

    @staticmethod
    def entry(handle=A):
        return {"handle": handle, "host": "claude", "status": "pending", "actions": ["reload"], "draft_seen": ("추천 문구", 0.0)}

    def test_확인_글자와_백스페이스_사이에는_다른_프로세스가_다른_세션에_보내지만_그_세션은_점유된_채_아무것도_받지_않는다(self):
        """도우미가 term_demo-a에 확인 글자를 넣고 백스페이스 전까지 기다리는 동안 다른 프로세스는 term_demo-b에 보낼 수 있고, term_demo-a에는 어떤 키도 보낼 수 없다."""
        # Given
        fake, orca, live = self.probing_session()
        outcome = {}

        def other_process_types():
            with self.acting("foreground"):
                orca.send(B, "/reload-plugins")
                try:
                    orca.keys(A, "z")
                except refresh_core.RefreshError as error:
                    outcome["refused"] = error.code
                outcome["lock_free_between"] = not sessions_lock_held()

        fake.when(lambda terminal_: terminal_.typed.get(A) == refresh.PROBE_KEY, other_process_types)

        # When
        with self.acting("helper"), patch.object(refresh_sessions, "read_marker", return_value=None):
            refresh.step(orca, self.entry(), {}, live)

        # Then
        self.assertEqual({"refused": "session_claimed", "lock_free_between": True}, outcome)
        self.assertEqual([refresh.PROBE_KEY, refresh.BACKSPACE], orca.keys_to(A))
        self.assertEqual([(B, "/reload-plugins", "foreground")], [item for item in orca.typed if item[0] == B])

    def test_한_프로세스가_확인_글자를_넣고_명령을_보내_확인될_때까지_다른_프로세스는_그_세션에_키를_보내지_않는다(self):
        """두 프로세스가 같은 놀고 있는 세션에 닿으면 먼저 확인 글자를 넣은 쪽의 백스페이스와 명령이 확인될 때까지 다른 쪽은 키를 보내지 않고, 확인된 뒤에 보낸다."""
        # Given
        fake, orca, live = self.probing_session()
        other, attempts = self.entry(), []

        def other_process_tries():
            with self.acting("other"):
                refresh.step(orca, other, {}, live)
                attempts.append(other["detail"])

        fake.when(lambda terminal_: terminal_.typed.get(A) == refresh.PROBE_KEY, other_process_tries)
        first = self.entry()

        # When
        with patch.object(refresh_sessions, "read_marker", return_value=None):
            with self.acting("foreground"):
                refresh.step(orca, first, {}, live)
            with self.acting("other"):
                refresh.step(orca, other, {}, live)
                attempts.append(other["detail"])
                before_confirmed = len(orca.typed)
            with self.acting("foreground"):
                refresh.step(orca, first, {}, live)
                refresh_claims.sweep([first])
            with self.acting("other"):
                refresh.step(orca, other, {}, live)

        # Then
        self.assertEqual(["session_claimed", "session_claimed"], attempts)
        self.assertEqual(("done", 3), (first["status"], before_confirmed))
        self.assertEqual([(A, refresh.PROBE_KEY, "foreground"), (A, refresh.BACKSPACE, "foreground"), (A, "/reload-plugins", "foreground")],
                         orca.typed[:before_confirmed])
        self.assertEqual("sent", other["status"])
        self.assertEqual("other", orca.typed[-1][2])

    def test_도우미가_지운_입력은_명령이_확인된_뒤_도우미가_되돌려_쓰고_그_사이_다른_프로세스는_키를_보내지_못한다(self):
        """term_demo-a의 입력 demo text를 지우고 보낸 명령이 확인될 때까지, 그리고 되돌려 쓰는 동안 다른 프로세스가 돌아도 term_demo-a에는 도우미의 키만 가고 입력은 그대로 돌아온다."""
        # Given
        fake = HookedOrca([terminal(A, "claude")], typed={A: "demo text"}, on_send=self.simulate)
        orca = self.guarded(fake)
        live = {A: terminal(A, "claude")}
        attempts = []

        def other_process_tries():
            with self.acting("other"):
                probe = {"handle": A, "host": "claude", "status": "pending", "actions": ["reload"]}
                refresh.step(orca, probe, {}, live)
                attempts.append(probe["detail"])
                try:
                    orca.keys(A, "z")
                except refresh_core.RefreshError as error:
                    attempts.append(error.code)

        fake.when(lambda terminal_: bool(terminal_.sent), other_process_tries)
        fake.when(lambda terminal_: terminal_.typed.get(A) == "demo text" and bool(terminal_.sent), other_process_tries)
        entry = {"handle": A, "host": "claude", "status": "pending", "actions": ["reload"], "draft_seen": ("demo text", 0.0)}

        # When
        with self.acting("helper"), patch.object(refresh_sessions, "read_marker", return_value=None):
            refresh_sessions.drive(orca, [entry], {"hosts": {"claude": {}}}, time.time() + 30, sleep=lambda seconds: None)

        # Then
        self.assertEqual(["session_claimed", "session_claimed"], attempts[:2])
        self.assertEqual({"helper"}, {who for _, _, who in orca.typed})
        self.assertEqual("demo text", fake.typed[A])
        self.assertEqual(("done", "restored"), (entry["status"], entry["input"]))
        with self.acting("other"):
            self.assertIsNone(refresh_claims.holder(A))


class SavedAnswerTest(ClaimCase):
    def question(self, handle, question_id="q1", reason="state_unreadable"):
        return {"id": question_id, "handle": handle, "terminal": f"…{handle[-6:]}", "host": "claude", "worktree": "/tmp/work", "title": None,
                "reason": reason, "background": None, "options": [], "answer": None, "session": None, "input_unrestorable": False}

    def holding_helper(self):
        path = self.session(A, RUNNING_TURN)
        fake = HookedOrca([terminal(A, "claude")], on_send=self.simulate)

        def abort_ends_turn(terminal_, handle, text):
            if text == refresh_interrupt.ESCAPE_KEY:
                terminal_.typed.pop(handle, None)
                with path.open("a") as stream:
                    for record in (turn_end(), RELOADED):
                        stream.write(json.dumps(record) + "\n")

        fake.on_keys = abort_ends_turn
        orca = self.guarded(fake)
        self.helper_state(self.queued_item(A, path), questions={"q1": self.question(A)}, question_seq=1)
        self.start_helper(orca)
        self.assertTrue(wait_until(lambda: self.claimed_by_helper(A)))
        return path, fake, orca

    def test_도우미가_점유한_세션에_interrupt를_답하면_decide는_보내지_않고_도우미가_Esc_한_번과_이어서_작업하라는_문장_한_번을_보낸다(self):
        """term_demo-a를 도우미가 점유한 동안 decide --answer q1=interrupt는 키를 하나도 보내지 않고 답을 저장하며, 도우미가 Esc 한 번을 보내고 명령이 확인된 뒤 이어서 작업하라는 문장을 한 번 보낸다."""
        # Given
        path, fake, orca = self.holding_helper()

        # When
        with patch.object(refresh, "Orca", return_value=orca):
            decided = refresh.command_decide(RUN_ID, ["q1=interrupt"], spawn=lambda run: 1)
        self.assertTrue(wait_until(lambda: refresh.load_run(RUN_ID)["sessions"].get(A, {}).get("continue_prompt") == "sent"))
        self.join_helpers()

        # Then
        self.assertEqual("answer_saved_for_helper", decided["sessions"][0]["detail"])
        self.assertEqual([(A, refresh_interrupt.ESCAPE_KEY, "helper"), (A, refresh_interrupt.CONTINUE_PROMPT, "helper")], orca.typed)
        self.assertEqual([], self.failures)

    def test_한번_저장된_답은_도우미의_다음_차례나_다른_도우미가_다시_적용하지_않는다(self):
        """저장된 interrupt 답은 처음 읽은 도우미 항목이 시각과 함께 소비하고, 같은 항목으로 되풀이한 차례나 다른 도우미의 차례가 와도 Esc를 다시 보내지 않는다."""
        # Given
        path, fake, orca = self.holding_helper()
        with patch.object(refresh, "Orca", return_value=orca):
            refresh.command_decide(RUN_ID, ["q1=interrupt"], spawn=lambda run: 1)
        self.assertTrue(wait_until(lambda: refresh.load_run(RUN_ID)["sessions"].get(A, {}).get("continue_prompt") == "sent"))
        self.join_helpers()
        again = {"handle": A, "host": "claude", "status": "pending", "actions": ["reload"]}

        # When
        with self.acting("second_helper"):
            refresh_decide.consume_answers(orca, RUN_ID, [again], refresh_follow.IdleWaiters(orca))
            refresh_decide.consume_answers(orca, RUN_ID, [again], refresh_follow.IdleWaiters(orca))

        # Then
        self.assertEqual(1, [text for _, text, _ in orca.typed].count(refresh_interrupt.ESCAPE_KEY))
        self.assertIsNotNone(refresh.load_run(RUN_ID)["pending_answers"]["q1"]["consumed_at"])
        self.assertNotIn("owes_continue", again)

    def test_잠금이_길게_잡혀_있어도_wait와_skip_답은_바로_저장하고_아무_키도_보내지_않는다(self):
        """sessions 잠금을 쥐고 있는 동안에도 decide --answer q1=wait와 q2=skip은 각각 5초 안에 답을 저장하고 돌아오며 키를 보내지 않는다."""
        # Given
        fake = FakeOrca([terminal(A, "claude"), terminal(B, "claude")])
        orca = self.guarded(fake)
        self.save_run(questions={"q1": self.question(A), "q2": self.question(B, "q2")}, question_seq=2)
        started = time.time()

        # When
        with refresh_core.exclusive("sessions"), patch.object(refresh, "Orca", return_value=orca):
            waited = refresh.command_decide(RUN_ID, ["q1=wait"], spawn=lambda run: 1)
            skipped = refresh.command_decide(RUN_ID, ["q2=skip"], spawn=lambda run: 1)

        # Then
        saved = refresh.load_run(RUN_ID)
        self.assertLess(time.time() - started, 5)
        self.assertEqual(("wait", "skip"), (saved["questions"]["q1"]["answer"], saved["questions"]["q2"]["answer"]))
        self.assertEqual(("deferred", "skipped"), (waited["sessions"][0]["status"], skipped["sessions"][0]["status"]))
        self.assertEqual([A], [item["handle"] for item in saved["follow_up"]])
        self.assertEqual([], orca.typed)


class InstallLockTest(ClaimCase):
    def test_Codex_설치_명령이_도는_동안에도_다른_세션은_명령을_받고_두번째_설치_작업은_설치_잠금을_기다린다(self):
        """첫 설치 작업이 plugin 명령을 실행하는 중에도 놀고 있는 Claude Code 세션은 다른 프로세스에서 명령을 받고, 두 번째 설치 작업은 첫 작업이 끝나야 자기 명령을 실행한다."""
        # Given
        self.save_run()
        calls, release = [], threading.Event()
        fake = self.guarded(FakeOrca([terminal(A, "claude")], on_send=self.simulate))

        def command(argv, timeout=60.0, check=True):
            calls.append(threading.current_thread().name)
            if len(calls) == 1:
                release.wait(WAIT_LIMIT)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        first = threading.Thread(target=lambda: refresh_install.run_install("codex", refresh.PLUGIN_ID, {}), name="first")
        second = threading.Thread(target=lambda: refresh_install.run_install("codex", refresh.PLUGIN_ID, {}), name="second")

        # When
        with patch.object(refresh_install.core, "run", command), patch.object(refresh_install.core, "executable", return_value="codex"), \
                patch.object(refresh_install, "install_gate", return_value=None), patch.object(refresh, "Orca", return_value=fake):
            first.start()
            self.assertTrue(wait_until(lambda: calls))
            second.start()
            result = refresh.command_apply(RUN_ID, "never", [A], 5, spawn=lambda run: 1)
            time.sleep(0.3)
            before_release = list(calls)
            release.set()
            first.join(WAIT_LIMIT)
            second.join(WAIT_LIMIT)

        # Then
        self.assertEqual("done", result["sessions"][0]["status"])
        self.assertEqual([(A, "/reload-plugins", "foreground")], fake.typed)
        self.assertEqual(["first"], before_release)
        self.assertEqual(["first", "first", "second", "second"], calls)
