from __future__ import annotations

import copy
import json
import os
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_orca_plugin_refresh as base
import test_refresh_claims as claims_base
import test_refresh_codex_busy as busy_base
import test_refresh_codex_origin as origin_base
import test_refresh_stale_sessions as stale_base
from test_orca_plugin_refresh import CODEX_EMPTY, RUNNING_TURN, FakeOrca, refresh, terminal

import refresh_claims
import refresh_core
import refresh_decide
import refresh_end
import refresh_follow
import refresh_interrupt
import refresh_orca
import refresh_resume
from refresh_core import RefreshError

A, B, C = "term_demo-a", "term_demo-b", "term_demo-c"
ESC = "\x1b"
HOUR = 3600.0
DRAFT = "쓰다 만 요청"
ONE = "suggestion one"


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


def typed_codex_line() -> list[str]:
    return CODEX_EMPTY[:2] + [f"› {DRAFT}"] + CODEX_EMPTY[3:]


class ReplacedProcessTest(origin_base.OriginCase):
    def replace_process(self, handle):
        """Another Codex process takes over the terminal and resumes the same rollout."""
        self.processes.table.pop(self.pids[handle])
        pid = self.processes.add(handle, ["codex", "-m", "demo-model", "--no-alt-screen"], "/tmp/codex", None, comm="codex",
                                 extra_env={"CODEX_HOME": "/tmp/profile"})
        self.family[pid] = {"ppid": 1, "started": time.time() - 0.1 * HOUR, "files": [str(self.rollouts[handle])]}
        self.pids[handle] = pid

    def test_질문_뒤_같은_롤아웃을_이어받은_새_프로세스에는_end가_아무것도_보내지_않고_process_changed로_기다린다(self):
        """term_demo-c에 end를 답하기 전에 같은 롤아웃을 다른 프로세스가 이어받았으면 Esc와 /exit를 보내지 않고 failed, process_changed로 보고하며 설치하지 않는다."""
        # Given
        self.orca_session(C, prompt_hours=26)
        question = self.update()["questions"][0]
        self.replace_process(C)

        # When
        decided = self.decide(f"{question['id']}=end")

        # Then
        self.assertEqual([], self.events)
        self.assertEqual([("failed", "process_changed")], [(item["status"], item["detail"]) for item in decided["sessions"]])
        self.assertEqual([], self.installed_codex())

    def test_한_롤아웃을_두_프로세스가_열고_있으면_Orca_세션에도_end를_묻지_않는다(self):
        """term_demo-c의 롤아웃을 다른 프로세스도 열고 있으면 하나뿐인 보유 프로세스가 없으므로 질문은 wait, interrupt, skip만 제공한다."""
        # Given
        self.orca_session(C, prompt_hours=26)
        pid = self.processes.add("term_demo-z", ["codex"], "/tmp/codex", None, comm="codex")
        self.family[pid] = {"ppid": 1, "started": time.time() - HOUR, "files": [str(self.rollouts[C])]}

        # When
        update = self.update()

        # Then
        self.assertEqual(["wait", "interrupt", "skip"], self.options(update["questions"][0]))


class CodexEndSafetyTest(stale_base.CodexStaleCase):
    after_escape = None

    def on_keys(self, fake, handle, text):
        super().on_keys(fake, handle, text)
        if text == ESC and self.after_escape:
            self.after_escape(fake, handle)

    def ended(self):
        question = self.asked(self.apply())
        return self.decide(f"{question['id']}=end")

    def test_Esc_뒤_롤아웃을_잃으면_중단으로_세지_않고_exit_없이_interrupt_unconfirmed로_끝난다(self):
        """term_demo-a: Esc 뒤 롤아웃을 읽을 수 없으면 기록된 중단이 없으므로 /exit를 보내지 않고 failed, interrupt_unconfirmed로 보고한다."""
        # Given
        self.aborts = False
        self.after_escape = lambda fake, handle: self.rollouts[handle].unlink()
        self.stale(30)

        # When
        result = self.ended()

        # Then
        self.assertEqual([("keys", ESC, busy_base.SESSION)], self.events)
        self.assertEqual([("failed", "interrupt_unconfirmed")], [(item["status"], item["detail"]) for item in result["sessions"]])

    def test_Esc_뒤_차례_종료만_기록되면_중단으로_세지_않고_exit_없이_interrupt_unconfirmed로_끝난다(self):
        """term_demo-a: Esc 뒤 롤아웃의 마지막 기록이 task_complete뿐이고 turn_aborted가 없으면 /exit를 보내지 않고 failed, interrupt_unconfirmed로 보고한다."""
        # Given
        self.aborts = False
        self.after_escape = lambda fake, handle: self.append(handle, "task_complete")
        self.stale(30)

        # When
        result = self.ended()

        # Then
        self.assertEqual([("keys", ESC, busy_base.SESSION)], self.events)
        self.assertEqual([("failed", "interrupt_unconfirmed")], [(item["status"], item["detail"]) for item in result["sessions"]])

    def test_Esc_뒤_입력줄에_글이_남아_있으면_exit를_보내지_않고_input_not_empty로_끝난다(self):
        """term_demo-a: 중단을 확인했어도 입력줄에 보내지 않은 글이 있으면 /exit를 보내지 않고 failed, input_not_empty로 보고한다."""
        # Given
        self.after_escape = lambda fake, handle: fake.screens.__setitem__(handle, typed_codex_line())
        self.stale(30)

        # When
        result = self.ended()

        # Then
        self.assertEqual([("keys", ESC, busy_base.SESSION)], self.events)
        self.assertEqual([("failed", "input_not_empty")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertFalse(result["ok"])

    def test_설치를_막지_않는_오래된_Codex_세션은_wait와_interrupt를_묻지_않고_넘기며_end와_keep만_따로_묻는다(self):
        """term_demo-a: 설치 게이트가 붙들지 않는 바쁜 오래된 Codex 세션은 아무것도 보내지 않고 resume을 남긴 deferred로 넘기며 end와 keep의 stale_session 질문만 돌려준다."""
        # Given
        self.stale(30)
        stamp = time.time() - 30 * HOUR
        os.utime(self.rollouts[busy_base.SESSION], (stamp, stamp))

        # When
        result = self.apply()

        # Then
        question = result["questions"][0]
        self.assertEqual(("stale_session", ["end", "keep"]), (question["reason"], stale_base.choices(question)))
        self.assertEqual(("deferred", ["resume"]), (self.view(result)["status"], self.view(result)["actions"]))
        self.assertEqual([], self.events)


class DeferredUnaffectedTest(stale_base.CodexStaleCase):
    def test_미루는_동안_오래된_세션이_되어도_설치가_붙들지_않는_Codex_세션에는_end와_keep만_묻고_자리를_지킨다(self):
        """term_demo-a: 설치 게이트가 붙들지 않는 Codex 세션이 도우미가 도는 동안 24시간을 넘기면 wait와 interrupt 없이 end와 keep의 질문만 저장하고, 세션은 awaiting_answer가 되지 않는다."""
        # Given
        self.stale(23.5)
        stamp = time.time() - 30 * HOUR
        os.utime(self.rollouts[busy_base.SESSION], (stamp, stamp))
        self.apply()

        # When
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 0.6):
            status = self.helper_shifting(1)

        # Then
        question = status["questions"][0]
        self.assertEqual(("stale_session", ["end", "keep"]), (question["reason"], stale_base.choices(question)))
        self.assertNotEqual("awaiting_answer", self.view(status)["status"])
        self.assertEqual([], self.events)


class ClaudeEndSafetyTest(stale_base.ClaudeStaleCase):
    def asked(self, fake, run_id):
        return self.apply(fake, run_id, spawned=None)["questions"][0]

    def decide_end(self, fake, run_id, question):
        return self.decide(fake, run_id, f"{question['id']}=end")

    def test_질문_뒤_터미널을_이어받은_새_프로세스에는_end가_Esc도_보내지_않고_process_changed로_끝난다(self):
        """term_demo-a: end를 답하기 전에 터미널의 Claude Code 프로세스가 바뀌었으면 Esc와 /exit를 보내지 않고 failed, process_changed로 보고한다."""
        # Given
        fake = self.stale(25)
        run_id = self.save_run()
        question = self.asked(fake, run_id)
        self.procs.table.pop(self.pid)
        self.pid = self.procs.add(A, stale_base.resume_base.LAUNCH_ARGS, stale_base.resume_base.OLD_EXE, stale_base.resume_base.CONFIG_DIR)
        sent_before = list(fake.sent)

        # When
        result = self.decide_end(fake, run_id, question)

        # Then
        self.assertEqual([], fake.keystrokes)
        self.assertEqual(sent_before, fake.sent)
        self.assertEqual([("failed", "process_changed")], [(item["status"], item["detail"]) for item in result["sessions"]])

    def test_하나뿐인_에이전트_프로세스를_찾지_못하면_end_질문을_만들지_않는다(self):
        """term_demo-a: 터미널의 프로세스를 찾지 못한 오래된 세션은 대기열에 넣되 end를 제안하는 질문을 만들지 않는다."""
        # Given
        self.procs.table.pop(self.pid)
        fake = self.stale(25)

        # When
        result = self.apply(fake)

        # Then
        self.queued(result)
        self.assertEqual([], result["questions"])

    def test_Esc_뒤_입력줄에_글이_남아_있으면_exit를_보내지_않고_input_not_empty로_끝난다(self):
        """term_demo-a: 중단을 확인했어도 입력줄에 쓰던 글이 있으면 /exit를 보내지 않고 failed, input_not_empty로 보고한다."""
        # Given
        fake = self.stale(25)
        inner = fake.on_keys
        fake.on_keys = lambda orca, handle, text: (inner(orca, handle, text), orca.typed.__setitem__(handle, DRAFT) if text == ESC else None)
        run_id = self.save_run()
        question = self.asked(fake, run_id)
        sent_before = list(fake.sent)

        # When
        result = self.decide_end(fake, run_id, question)

        # Then
        self.assertEqual(sent_before, fake.sent)
        self.assertEqual([("failed", "input_not_empty")], [(item["status"], item["detail"]) for item in result["sessions"]])

    def test_대기열에_넣은_세션의_end는_첫_대기_뒤에_끝난_프로세스도_늦은_종료로_받아들인다(self):
        """term_demo-a: 명령을 대기열에 넣은 세션이 /exit 뒤 첫 대기 시간이 지나서야 끝나도 늦은 종료 확인 안에 끝났으면 exit_timeout 없이 skipped, ended_by_user로 보고한다."""
        # Given
        fake = self.stale(25)
        self.hang_exit = True
        run_id = self.save_run()
        question = self.asked(fake, run_id)
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds
            if now >= 3 and (A, "/exit") in fake.sent:
                self.procs.table.pop(self.pid, None)

        # When
        with (patch.object(refresh_resume, "time", SimpleNamespace(time=lambda: now)),
              patch.object(refresh_resume, "POLL", 1.0),
              patch.object(refresh_resume, "EXIT_TIMEOUT", 2.0),
              patch.object(refresh_resume, "LATE_EXIT_TIMEOUT", 5.0)):
            result = self.decide(fake, run_id, f"{question['id']}=end", sleep=sleep)

        # Then
        self.assertEqual([("skipped", "ended_by_user")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertEqual(3.0, now)


class GateFailureTest(origin_base.OriginCase):
    def test_프로세스_목록을_읽지_못해도_36시간_된_진행_중_롤아웃은_설치를_막고_보고한다(self):
        """36시간 동안 수정되지 않은 진행 중 롤아웃이 있을 때 프로세스 목록을 읽지 못하면 게이트는 그 롤아웃을 남겨 update_deferred_unknown_session_state로 막고, 어떤 설치 명령도 돌지 않는다."""
        # Given
        path = self.exec_run("silent", started_hours=36, age=36 * HOUR)

        def unreadable():
            raise RefreshError("process_list_failed", "The process list could not be read.")

        self.system = replace(self.system, list_processes=unreadable)

        # When
        update = self.update()
        gate = refresh.install_gate("codex")

        # Then
        self.assertEqual("update_deferred_unknown_session_state", update["hosts"]["codex"]["error"]["code"])
        self.assertEqual(([str(path)], True), (gate.details["rollouts"], gate.details["process_list_failed"]))
        self.assertEqual([], self.installed_codex())

    def test_프로세스_목록을_읽지_못해도_차례를_끝낸_롤아웃만_있으면_막지_않는다(self):
        """프로세스 목록을 읽지 못해도 모든 롤아웃이 차례 끝을 기록했으면 게이트는 아무것도 막지 않는다."""
        # Given
        self.exec_run("done", started_hours=36, age=36 * HOUR, tail="task_complete")

        def unreadable():
            raise RefreshError("process_list_failed", "The process list could not be read.")

        self.system = replace(self.system, list_processes=unreadable)

        # When
        gate = refresh.install_gate("codex")

        # Then
        self.assertIsNone(gate)


class ConcurrentAnswerTest(origin_base.OriginCase):
    def test_같은_질문을_읽은_두_호출_중_나중_호출은_저장된_skip을_덮어쓰지_않고_question_unknown으로_거절한다(self):
        """term_demo-c의 같은 질문을 두 호출이 읽은 뒤 첫 호출이 skip을 저장하면, 낡은 상태를 가진 두 번째 end 호출은 question_unknown으로 거절되고 Esc도 설치도 없다."""
        # Given
        self.orca_session(C, prompt_hours=26)
        question = self.update()["questions"][0]
        snapshot = copy.deepcopy(refresh.load_run(self.run_id))
        self.decide(f"{question['id']}=skip")
        real, reads = refresh_decide.load_run, []
        stale_once = lambda run_id: snapshot if not reads and not reads.append(1) else real(run_id)

        # When
        with patch.object(refresh_decide, "load_run", stale_once), self.assertRaises(RefreshError) as raised:
            self.decide(f"{question['id']}=end")

        # Then
        saved = refresh.load_run(self.run_id)
        self.assertEqual("question_unknown", raised.exception.code)
        self.assertEqual(("skip", "skipped_by_user"), (saved["questions"][question["id"]]["answer"], saved["codex_install"]["status"]))
        self.assertEqual([], self.events)
        self.assertEqual([], self.installed_codex())


class TwoInterruptsTest(origin_base.OriginCase):
    def test_오래된_진행_중_롤아웃_두_개에_interrupt를_답하면_두_세션_모두_Esc를_받는다(self):
        """30분 넘게 수정되지 않았지만 살아 있는 프로세스가 열고 있는 진행 중 롤아웃 두 개에 interrupt를 답하면 term_demo-a와 term_demo-b가 각자 Esc를 한 번씩 받는다."""
        # Given
        for handle in (A, B):
            self.orca_session(handle, prompt_hours=10)
            stamp = time.time() - 10 * HOUR
            os.utime(self.rollouts[handle], (stamp, stamp))
        update = self.update()
        answers = [f"{item['id']}=interrupt" for item in update["questions"]]

        # When
        self.decide(*answers)

        # Then
        self.assertEqual([("keys", ESC, A), ("keys", ESC, B)], sorted(event for event in self.events if event[0] == "keys"))


class PendingInterruptTest(claims_base.ClaimCase):
    def pending(self, session):
        path = self.session(A, RUNNING_TURN)
        self.save_run(pending_answers={"q1": {"handle": A, "choice": "interrupt", "saved_at": refresh.now(), "session": session or str(path)}})
        return {"handle": A, "host": "claude", "status": "deferred", "actions": ["reload"]}

    def consume(self, fake, entry):
        with patch.object(refresh_decide, "INTERRUPT_SECONDS", 0.05), self.acting("helper"):
            refresh_decide.consume_answers(fake, claims_base.RUN_ID, [entry], refresh_follow.IdleWaiters(fake), sleep=lambda seconds: None)

    def test_다른_대화가_된_터미널에는_저장된_interrupt가_Esc를_보내지_않고_session_replaced로_끝난다(self):
        """저장된 interrupt 답이 가리킨 대화가 아닌 다른 기록을 term_demo-a가 쓰고 있으면 도우미는 Esc를 보내지 않고 failed, session_replaced로 끝낸다."""
        # Given
        fake = FakeOrca([terminal(A, "claude")])
        entry = self.pending("/tmp/other-conversation.jsonl")

        # When
        self.consume(fake, entry)

        # Then
        self.assertEqual([], fake.keystrokes)
        self.assertEqual(("failed", "session_replaced"), (entry["status"], entry["detail"]))
        self.assertNotIn("owes_continue", entry)

    def test_차례가_15초_안에_멈추지_않으면_도우미는_Esc_한_번_뒤_interrupt_unconfirmed로_끝내고_이어_작업을_요청하지_않는다(self):
        """term_demo-a의 차례 기록이 Esc 뒤에도 바쁘면 도우미는 한도 뒤 failed, interrupt_unconfirmed로 끝내고 owes_continue를 남기지 않는다."""
        # Given
        fake = FakeOrca([terminal(A, "claude")])
        entry = self.pending(None)

        # When
        self.consume(fake, entry)

        # Then
        self.assertEqual([(A, ESC)], fake.keystrokes)
        self.assertEqual(("failed", "interrupt_unconfirmed"), (entry["status"], entry["detail"]))
        self.assertNotIn("owes_continue", entry)


class ForeignClaimTest(claims_base.ClaimCase):
    def test_다른_프로세스가_점유한_동안_end_답은_소비되지_않고_점유가_풀린_뒤_한_번_적용된다(self):
        """term_demo-a를 다른 프로세스가 점유한 동안 도우미는 저장된 end 답을 소비하지 않고 항목을 그대로 두며, 점유가 풀리면 end를 한 번 적용해 ended_by_user로 끝낸다."""
        # Given
        path = self.session(A, RUNNING_TURN)
        self.save_run(pending_answers={"q1": {"handle": A, "choice": "end", "saved_at": refresh.now(), "session": str(path)}})
        entry = {"handle": A, "host": "claude", "status": "deferred", "actions": ["reload"]}
        fake = FakeOrca([terminal(A, "claude")])
        with self.acting("other"):
            refresh_claims.take(A)

        # When
        with patch.object(refresh_end, "end_orca_session", return_value=refresh_end.ENDED), self.acting("helper"):
            refresh_decide.consume_answers(fake, claims_base.RUN_ID, [entry], refresh_follow.IdleWaiters(fake))
            held = (entry["status"], refresh.load_run(claims_base.RUN_ID)["pending_answers"]["q1"].get("consumed_at"))
            self.live.discard("other")
            refresh_decide.consume_answers(fake, claims_base.RUN_ID, [entry], refresh_follow.IdleWaiters(fake))

        # Then
        self.assertEqual(("deferred", None), held)
        self.assertEqual(("skipped", "ended_by_user"), (entry["status"], entry["detail"]))
        self.assertIsNotNone(refresh.load_run(claims_base.RUN_ID)["pending_answers"]["q1"]["consumed_at"])


class ClaimSkewTest(unittest.TestCase):
    def setUp(self):
        base.isolate_state(self)

    def test_같은_프로세스의_시작_시각을_다른_시계로_다시_재도_1틱_안이면_내_점유로_본다(self):
        """pid가 같고 시작 시각이 마이크로초 어긋난 점유 기록은 내 점유이고, 몇 초 어긋나거나 pid가 다르면 아니다."""
        # Given
        record = {"pid": 4242, "started": 100.0}

        # When
        results = []
        for started, pid in ((100.000001, 4242), (100.5, 4242), (100.000001, 4243)):
            with patch.object(refresh_claims, "me", lambda started=started, pid=pid: {"pid": pid, "started": started}):
                results.append(refresh_claims.mine(record))

        # Then
        self.assertEqual([True, False, False], results)

    def test_옮겨_받은_도우미가_자기_시작_시각을_다시_재도_자기_점유를_취한다(self):
        """전경 프로세스가 도우미 pid의 시작 시각으로 옮긴 점유를, 도우미가 1마이크로초 다르게 잰 자기 시작 시각으로도 take가 True로 이어받는다."""
        # Given
        with patch.object(refresh_claims, "me", lambda: {"pid": 4242, "started": 100.0}), patch.object(refresh_claims, "process_started_at", lambda pid: 100.0):
            refresh_claims.take(A)
            claim = refresh_claims.read()[A]
        record = {**claim, "pid": 5151, "started": 100.0}
        refresh_claims.save_json(refresh_claims.claims_path(), {A: record})

        # When
        with patch.object(refresh_claims, "me", lambda: {"pid": 5151, "started": 100.000001}), patch.object(refresh_claims, "alive", lambda item: True):
            taken = refresh_claims.take(A)

        # Then
        self.assertTrue(taken)


class ClosedClaimTest(claims_base.ClaimCase):
    def test_다른_프로세스가_점유한_터미널은_close가_Orca에_닫기를_요청하지_않고_session_claimed를_낸다(self):
        """term_demo-a를 다른 프로세스가 점유한 동안 close는 terminal close를 Orca에 보내지 않고 session_claimed를 내며, 점유가 풀리면 닫는다."""
        # Given
        calls = []

        class Recording(refresh_orca.Orca):
            def __init__(self):
                self.command = ["orca"]

            def call(self, *args, timeout=30.0):
                calls.append(args)
                return {}

        with self.acting("other"):
            refresh_claims.take(A)

        # When
        with self.acting("foreground"), self.assertRaises(RefreshError) as raised:
            Recording().close(A)
        blocked = list(calls)
        self.live.discard("other")
        with self.acting("foreground"):
            Recording().close(A)

        # Then
        self.assertEqual(("session_claimed", []), (raised.exception.code, blocked))
        self.assertEqual([("terminal", "close", "--terminal", A)], calls)


class ConcurrentApplyTest(claims_base.ClaimCase):
    def entry(self):
        return {"handle": A, "host": "claude", "status": "awaiting_answer", "ask": "dialog_open", "initiator": False, "actions": ["reload"],
                "title": None, "worktree": None, "background": False, "asked_transcript": None}

    def test_같은_세션을_동시에_묻은_두_apply는_먼저_저장된_질문을_그대로_돌려주고_하나만_남긴다(self):
        """term_demo-a가 awaiting_answer인 두 apply가 같은 낡은 상태를 읽고 차례로 저장해도 두 번째는 첫 질문 q1을 다시 돌려주고, 상태에는 q1 하나만 남아 q1에 답할 수 있다."""
        # Given
        self.save_run()
        first, second = self.entry(), self.entry()
        before = refresh.load_run(claims_base.RUN_ID)

        # When
        created = refresh.commit_apply(claims_base.RUN_ID, "auto", [first], [first], lambda run: 1)
        with patch.object(refresh, "load_run", lambda run_id: copy.deepcopy(before)):
            again = refresh.commit_apply(claims_base.RUN_ID, "auto", [second], [second], lambda run: 1)

        # Then
        saved = refresh.load_run(claims_base.RUN_ID)["questions"]
        self.assertEqual((["q1"], ["q1"], ["q1"]), ([item["id"] for item in created], [item["id"] for item in again], list(saved)))


class DeniedBackspaceOrca(FakeOrca):
    def keys(self, handle, text):
        if text == refresh.BACKSPACE:
            raise RefreshError("already_running", "Another refresh run is still typing into a session.")
        super().keys(handle, text)


class ProbeBackspaceTest(unittest.TestCase):
    drive_setup = base.DriveTest.setUp
    write_marker = base.DriveTest.write_marker
    simulate = base.DriveTest.simulate

    def setUp(self):
        self.drive_setup()

    def test_확인_글자를_지우는_백스페이스가_잠금_시간을_넘기면_새로고침으로_보고하지_않고_글자_위치를_알린다(self):
        """term_demo-a의 확인 글자를 지우는 백스페이스가 막히면 명령을 보내지 않고 failed, probe_character_left와 글자 위치로 끝낸다."""
        # Given
        self.write_marker(A, "claude", transcript=Path(self.temp.name) / "demo-original.jsonl")
        fake = DeniedBackspaceOrca([terminal(A, "claude")], on_send=self.simulate, ghosts={A: ONE})
        live = {A: terminal(A, "claude")}
        entry = refresh.plan_sessions(fake, self.state, "never", [])[0]

        # When
        for _ in range(4):
            if entry["status"] == "pending":
                refresh.step(fake, entry, self.state["hosts"]["claude"], live)
        refresh.drive(fake, [entry], self.state, time.time() + 0.2, sleep=lambda seconds: None)

        # Then
        self.assertEqual(("failed", "probe_character_left", 1), (entry["status"], entry["detail"], entry["probe_position"]))
        self.assertEqual([], fake.sent)


if __name__ == "__main__":
    unittest.main()
